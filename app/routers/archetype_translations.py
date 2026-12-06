"""HTTP router for unified archetype translations at ``/translate/archetype``."""

from __future__ import annotations

import asyncio
import hashlib
import json
from typing import Annotated, Any, Literal
from urllib.parse import unquote

from fastapi import (
    APIRouter,
    Depends,
    Header,
    HTTPException,
    Path,
    Query,
    Request,
    Response,
    status,
)
from pydantic import AliasChoices, BaseModel, ConfigDict, Field

from .. import config
from ..api_tokens import (
    ApiTokenError,
    ApiTokenPrincipal,
    api_token_http_exception,
    authenticate_api_token,
    extract_api_token,
)
from ..archetype_coverage import (
    analyze_coverage,
    resolve_archetype_suggestions,
    resolve_deck_code_for_archetype,
)
from ..archetype_labels import clean_name
from ..archetype_translations import (
    CONTROL_CHARS_RE,
    LATIN_RE,
    MAX_BULK_ITEMS,
    MAX_NAME_LENGTH,
    MAX_REGEX_LENGTH,
    ArchetypeTranslationError,
    bulk_replace,
    bulk_upsert,
    create_translation,
    delete_translation,
    get_dictionary_snapshot,
    list_history,
    list_translations,
    public_row,
    translate_names,
    undo_batch,
    update_translation,
)

router = APIRouter(prefix="/translate/archetype", tags=["Archetype translations"])


def _require_admin_principal(
    request: Request,
    authorization: Annotated[str | None, Header()] = None,
    x_api_key: Annotated[str | None, Header()] = None,
) -> ApiTokenPrincipal:
    cached = getattr(request.state, "api_token_principal", None)
    if isinstance(cached, ApiTokenPrincipal):
        if not cached.has_scope("admin"):
            raise api_token_http_exception(
                ApiTokenError(
                    "INSUFFICIENT_SCOPE",
                    "API token requires the admin scope",
                    status_code=403,
                )
            )
        return cached
    expected = config.api_key()
    if not expected and x_api_key and not x_api_key.startswith("khs_v1_"):
        raise HTTPException(status_code=503, detail="Admin API key is not configured")
    try:
        supplied = extract_api_token(authorization, x_api_key)
        return authenticate_api_token(
            supplied,
            required_scope="admin",
            legacy_key=expected,
        )
    except ApiTokenError as error:
        raise api_token_http_exception(error) from None


AdminPrincipal = Annotated[ApiTokenPrincipal, Depends(_require_admin_principal)]


def _resolve_actor(
    principal: ApiTokenPrincipal,
    x_actor_name: str | None = None,
    x_actor_id: str | None = None,
) -> tuple[str, str]:
    """Return ``(display_actor, token_id)`` preserving token-level audit attribution."""
    raw = x_actor_name or x_actor_id or ""
    if raw:
        stripped = CONTROL_CHARS_RE.sub("", unquote(raw))
        decoded = clean_name(stripped)[:80]
        if decoded:
            return f"{decoded} ({principal.id})", principal.id
    label = principal.name or principal.id
    return f"{label} ({principal.id})" if principal.name else principal.id, principal.id


def _representation_etag(route_id: str, revision: int, params: dict[str, Any]) -> str:
    canonical = json.dumps(
        {"r": route_id, "v": revision, "p": params},
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]
    return f'"at-r{revision}-{digest}"'


def _matches_etag(if_none_match: str | None, etag: str) -> bool:
    if not if_none_match:
        return False
    for raw in if_none_match.split(","):
        token = raw.strip()
        if token == "*" or token == etag or token == f"W/{etag}":
            return True
    return False


def _to_http_error(exc: ArchetypeTranslationError) -> HTTPException:
    return HTTPException(
        status_code=exc.status_code,
        detail={"code": exc.code, "message": exc.message},
    )


class BatchTranslateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    names: list[Annotated[str, Field(max_length=MAX_NAME_LENGTH)]] = Field(
        min_length=1, max_length=MAX_BULK_ITEMS
    )
    mode: Literal["layered", "table"] = "layered"
    disambiguate: bool = False


class CreateTranslationRequest(BaseModel):
    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    name_en: str = Field(
        validation_alias=AliasChoices("name_en", "nameEn"),
        min_length=1,
        max_length=MAX_NAME_LENGTH,
    )
    name_ru: str = Field(
        validation_alias=AliasChoices("name_ru", "nameRu"),
        min_length=1,
        max_length=MAX_NAME_LENGTH,
    )


class UpdateTranslationRequest(BaseModel):
    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    name_en: str | None = Field(
        default=None,
        validation_alias=AliasChoices("name_en", "nameEn"),
        min_length=1,
        max_length=MAX_NAME_LENGTH,
    )
    name_ru: str | None = Field(
        default=None,
        validation_alias=AliasChoices("name_ru", "nameRu"),
        min_length=1,
        max_length=MAX_NAME_LENGTH,
    )


class BulkUpsertItem(BaseModel):
    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    name_en: str = Field(
        validation_alias=AliasChoices("name_en", "nameEn"),
        min_length=1,
        max_length=MAX_NAME_LENGTH,
    )
    name_ru: str = Field(
        validation_alias=AliasChoices("name_ru", "nameRu"),
        min_length=1,
        max_length=MAX_NAME_LENGTH,
    )


class BulkUpsertRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    items: list[BulkUpsertItem] = Field(min_length=1, max_length=MAX_BULK_ITEMS)
    overwrite_manual: bool = Field(
        default=True,
        validation_alias=AliasChoices("overwrite_manual", "overwriteManual"),
    )
    dry_run: bool = Field(
        default=False,
        validation_alias=AliasChoices("dry_run", "dryRun"),
    )


class BulkReplaceRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    find: str = Field(min_length=1, max_length=MAX_REGEX_LENGTH)
    replace: str = Field(default="", max_length=MAX_NAME_LENGTH)
    field: Literal["name_ru", "name_en"] = "name_ru"
    use_regex: bool = Field(
        default=False,
        validation_alias=AliasChoices("use_regex", "useRegex"),
    )
    match_case: bool = Field(
        default=False,
        validation_alias=AliasChoices("match_case", "matchCase"),
    )
    whole_word: bool = Field(
        default=False,
        validation_alias=AliasChoices("whole_word", "wholeWord"),
    )
    source: Literal["manual", "blizzcore"] | None = None
    class_key: str | None = Field(
        default=None,
        validation_alias=AliasChoices("class_key", "classKey"),
        max_length=40,
    )
    ids: list[int] | None = Field(default=None, max_length=5_000)
    dry_run: bool = Field(
        default=True,
        validation_alias=AliasChoices("dry_run", "dryRun"),
    )


def _format_translation_item(result: Any) -> dict[str, Any]:
    return {
        "source": result.source,
        "name_en": result.source,
        "translated": result.translated,
        "name_ru": result.translated,
        "match": result.match,
        "source_type": result.source_type,
        "borrowed_from": result.borrowed_from,
    }


@router.get(
    "",
    summary="Translate one or more archetype names, or list the archetype translation dictionary",
)
def get_or_translate_archetypes(
    request: Request,
    response: Response,
    name: Annotated[
        list[Annotated[str, Field(max_length=MAX_NAME_LENGTH)]] | None,
        Query(description="One or more English archetype names to translate."),
    ] = None,
    names: str | None = Query(
        default=None,
        max_length=8_000,
        description="Comma-separated list of English archetype names to translate.",
    ),
    mode: Literal["layered", "table"] = Query("layered"),
    disambiguate: bool = Query(False),
    search: str | None = Query(default=None, max_length=180),
    source: Literal["manual", "blizzcore"] | None = Query(default=None),
    class_key: str | None = Query(default=None, max_length=40),
    has_latin: bool | None = Query(default=None),
    only_duplicates: bool = Query(default=False),
    sort: Literal["name", "recent"] = Query("name"),
    include_map: bool = Query(default=False),
    limit: int = Query(2_000, ge=1, le=5_000),
    offset: int = Query(0, ge=0, le=50_000),
) -> Any:
    lookup_names: list[str] = []
    if name:
        lookup_names.extend(clean_name(n) for n in name if clean_name(n))
    if names:
        for raw_part in names.split(","):
            part = clean_name(raw_part)
            if not part:
                continue
            if len(part) > MAX_NAME_LENGTH:
                raise HTTPException(
                    status_code=422,
                    detail=f"Each archetype name must be at most {MAX_NAME_LENGTH} characters",
                )
            lookup_names.append(part)

    if lookup_names and len(lookup_names) > MAX_BULK_ITEMS:
        raise HTTPException(
            status_code=422,
            detail=f"At most {MAX_BULK_ITEMS} names can be translated per request",
        )

    # Single atomic snapshot for the entire request (ETag, items, maps).
    snapshot = get_dictionary_snapshot()

    if lookup_names:
        etag = _representation_etag(
            "lookup",
            snapshot.revision,
            {"names": lookup_names, "mode": mode, "disambiguate": disambiguate},
        )
        cache_header = "public, max-age=30, stale-while-revalidate=300"
        if _matches_etag(request.headers.get("if-none-match"), etag):
            return Response(
                status_code=status.HTTP_304_NOT_MODIFIED,
                headers={"ETag": etag, "Cache-Control": cache_header},
            )
        results, revision = translate_names(
            lookup_names, mode=mode, disambiguate=disambiguate, snapshot=snapshot
        )
        response.headers["ETag"] = etag
        response.headers["Cache-Control"] = cache_header
        formatted = [_format_translation_item(r) for r in results]
        payload: dict[str, Any] = {
            "success": True,
            "revision": revision,
            "count": len(formatted),
            "items": formatted,
        }
        if len(formatted) == 1:
            first = formatted[0]
            payload.update(
                {
                    "name": first["name_en"],
                    "translated": first["translated"],
                    "match": first["match"],
                    "source": first["source_type"],
                    "borrowed_from": first["borrowed_from"],
                }
            )
        return payload

    etag = _representation_etag(
        "list",
        snapshot.revision,
        {
            "search": search,
            "source": source,
            "class_key": class_key,
            "has_latin": has_latin,
            "only_duplicates": only_duplicates,
            "sort": sort,
            "include_map": include_map,
            "limit": limit,
            "offset": offset,
        },
    )
    cache_header = "public, max-age=15, stale-while-revalidate=300"
    if _matches_etag(request.headers.get("if-none-match"), etag):
        return Response(
            status_code=status.HTTP_304_NOT_MODIFIED,
            headers={"ETag": etag, "Cache-Control": cache_header},
        )

    listing = list_translations(
        search=search,
        source=source,
        class_key=class_key,
        has_latin=has_latin,
        only_duplicates=only_duplicates,
        sort=sort,
        limit=limit,
        offset=offset,
        include_actor=False,
        snapshot=snapshot,
    )
    response.headers["ETag"] = etag
    response.headers["Cache-Control"] = cache_header
    out: dict[str, Any] = {"success": True, **listing}
    if include_map:
        out["layered_map"] = snapshot.layered_map
        out["table_map"] = snapshot.table_map
    return out


@router.post(
    "/batch",
    summary="Translate a batch of English archetype names to Russian",
)
def batch_translate_archetypes(payload: BatchTranslateRequest) -> dict[str, Any]:
    results, revision = translate_names(
        payload.names,
        mode=payload.mode,
        disambiguate=payload.disambiguate,
    )
    formatted = [_format_translation_item(r) for r in results]
    return {
        "success": True,
        "revision": revision,
        "count": len(formatted),
        "items": formatted,
    }


@router.get(
    "/dictionary",
    summary="Full archetype translation dictionary snapshot with layered map and strong ETag",
)
def get_archetype_dictionary(request: Request, response: Response) -> Any:
    snapshot = get_dictionary_snapshot()
    etag = _representation_etag("dictionary", snapshot.revision, {})
    cache_header = "public, max-age=15, stale-while-revalidate=300"
    if _matches_etag(request.headers.get("if-none-match"), etag):
        return Response(
            status_code=status.HTTP_304_NOT_MODIFIED,
            headers={"ETag": etag, "Cache-Control": cache_header},
        )
    response.headers["ETag"] = etag
    response.headers["Cache-Control"] = cache_header
    return {
        "success": True,
        "revision": snapshot.revision,
        "updated_at": snapshot.updated_at,
        "count": len(snapshot.items),
        "items": [public_row(item) for item in snapshot.items],
        "layered_map": snapshot.layered_map,
        "table_map": snapshot.table_map,
        "stats": snapshot.stats,
        "duplicates": list(snapshot.duplicates),
    }


@router.get(
    "/coverage",
    summary="Compare the translation table against all observed HSGuru matchups, meta slices, and catalogs",
)
async def archetype_coverage(
    response: Response,
    _principal: AdminPrincipal,
    include_extra: bool = Query(False),
) -> dict[str, Any]:
    response.headers["Cache-Control"] = "private, no-store"
    return await asyncio.to_thread(analyze_coverage, include_extra=include_extra)


@router.get(
    "/deck-code",
    summary="Find a likely deck code for an archetype name (local cache, catalogs, DB, else HSGuru)",
)
async def archetype_deck_code(
    response: Response,
    _principal: AdminPrincipal,
    name: str = Query(..., min_length=1, max_length=120),
    allow_upstream: bool = Query(True),
) -> dict[str, Any]:
    response.headers["Cache-Control"] = "private, no-store"
    cleaned = clean_name(name)
    if (
        not cleaned
        or len(cleaned) > 120
        or CONTROL_CHARS_RE.search(cleaned)
        or not LATIN_RE.search(cleaned)
    ):
        raise HTTPException(
            status_code=400, detail="Нужно английское название архетипа"
        )
    return await resolve_deck_code_for_archetype(
        cleaned, allow_upstream=allow_upstream
    )


@router.get(
    "/suggestions",
    summary="Suggest Russian archetype translations from hs-manacost.ru articles, VS meta-reports, card names, and learned dictionary stems",
)
async def archetype_translation_suggestions(
    response: Response,
    _principal: AdminPrincipal,
    name: str = Query(..., min_length=1, max_length=180),
    deck_code: str | None = Query(default=None, max_length=320),
    limit: int = Query(6, ge=1, le=12),
) -> dict[str, Any]:
    response.headers["Cache-Control"] = "private, no-store"
    cleaned = clean_name(name)
    if (
        not cleaned
        or len(cleaned) > MAX_NAME_LENGTH
        or CONTROL_CHARS_RE.search(cleaned)
        or not LATIN_RE.search(cleaned)
    ):
        raise HTTPException(
            status_code=400, detail="Нужно английское название архетипа"
        )
    return await asyncio.to_thread(
        resolve_archetype_suggestions,
        cleaned,
        deck_code=deck_code,
        limit=limit,
    )


@router.post(
    "/items",
    status_code=status.HTTP_201_CREATED,
    summary="Create a manual archetype translation",
)
def create_archetype_translation(
    payload: CreateTranslationRequest,
    response: Response,
    principal: AdminPrincipal,
    x_actor_name: Annotated[str | None, Header(alias="X-Actor-Name")] = None,
    x_actor_id: Annotated[str | None, Header(alias="X-Actor-Id")] = None,
) -> dict[str, Any]:
    response.headers["Cache-Control"] = "private, no-store"
    actor, token_id = _resolve_actor(principal, x_actor_name, x_actor_id)
    try:
        item, revision, batch_id = create_translation(
            name_en=payload.name_en,
            name_ru=payload.name_ru,
            actor=actor,
            token_id=token_id,
        )
    except ArchetypeTranslationError as exc:
        raise _to_http_error(exc) from None
    return {
        "success": True,
        "item": item,
        "revision": revision,
        "batch_id": batch_id,
    }


@router.patch(
    "/items/{item_id}",
    summary="Update an archetype translation",
)
def update_archetype_translation(
    payload: UpdateTranslationRequest,
    response: Response,
    principal: AdminPrincipal,
    item_id: int = Path(..., ge=1),
    x_actor_name: Annotated[str | None, Header(alias="X-Actor-Name")] = None,
    x_actor_id: Annotated[str | None, Header(alias="X-Actor-Id")] = None,
) -> dict[str, Any]:
    response.headers["Cache-Control"] = "private, no-store"
    actor, token_id = _resolve_actor(principal, x_actor_name, x_actor_id)
    try:
        item, revision, batch_id = update_translation(
            item_id,
            name_en=payload.name_en,
            name_ru=payload.name_ru,
            actor=actor,
            token_id=token_id,
        )
    except ArchetypeTranslationError as exc:
        raise _to_http_error(exc) from None
    return {
        "success": True,
        "item": item,
        "revision": revision,
        "batch_id": batch_id,
    }


@router.delete(
    "/items/{item_id}",
    summary="Delete an archetype translation (undoable via history)",
)
def delete_archetype_translation(
    response: Response,
    principal: AdminPrincipal,
    item_id: int = Path(..., ge=1),
    x_actor_name: Annotated[str | None, Header(alias="X-Actor-Name")] = None,
    x_actor_id: Annotated[str | None, Header(alias="X-Actor-Id")] = None,
) -> dict[str, Any]:
    response.headers["Cache-Control"] = "private, no-store"
    actor, token_id = _resolve_actor(principal, x_actor_name, x_actor_id)
    try:
        deleted, revision, batch_id = delete_translation(
            item_id, actor=actor, token_id=token_id
        )
    except ArchetypeTranslationError as exc:
        raise _to_http_error(exc) from None
    return {
        "success": True,
        "deleted": deleted,
        "revision": revision,
        "batch_id": batch_id,
    }


@router.post(
    "/bulk-upsert",
    summary="Batch create or update multiple archetype translations in one atomic transaction",
)
def bulk_upsert_archetypes(
    payload: BulkUpsertRequest,
    response: Response,
    principal: AdminPrincipal,
    x_actor_name: Annotated[str | None, Header(alias="X-Actor-Name")] = None,
    x_actor_id: Annotated[str | None, Header(alias="X-Actor-Id")] = None,
) -> dict[str, Any]:
    response.headers["Cache-Control"] = "private, no-store"
    actor, token_id = _resolve_actor(principal, x_actor_name, x_actor_id)
    try:
        result = bulk_upsert(
            [item.model_dump() for item in payload.items],
            actor=actor,
            token_id=token_id,
            overwrite_manual=payload.overwrite_manual,
            dry_run=payload.dry_run,
        )
    except ArchetypeTranslationError as exc:
        raise _to_http_error(exc) from None
    return {"success": True, **result}


@router.post(
    "/bulk-replace",
    summary="Bulk find-and-replace across archetype translations (with dry-run diff preview and atomic undo)",
)
def bulk_replace_archetypes(
    payload: BulkReplaceRequest,
    response: Response,
    principal: AdminPrincipal,
    x_actor_name: Annotated[str | None, Header(alias="X-Actor-Name")] = None,
    x_actor_id: Annotated[str | None, Header(alias="X-Actor-Id")] = None,
) -> dict[str, Any]:
    response.headers["Cache-Control"] = "private, no-store"
    actor, token_id = _resolve_actor(principal, x_actor_name, x_actor_id)
    try:
        result = bulk_replace(
            find=payload.find,
            replace=payload.replace,
            field=payload.field,
            use_regex=payload.use_regex,
            match_case=payload.match_case,
            whole_word=payload.whole_word,
            source=payload.source,
            class_key=payload.class_key,
            ids=payload.ids,
            actor=actor,
            token_id=token_id,
            dry_run=payload.dry_run,
        )
    except ArchetypeTranslationError as exc:
        raise _to_http_error(exc) from None
    return {"success": True, **result}


@router.get(
    "/history",
    summary="Recent single and bulk archetype translation changes",
)
def archetype_translation_history(
    response: Response,
    _principal: AdminPrincipal,
    limit: int = Query(50, ge=1, le=200),
) -> dict[str, Any]:
    response.headers["Cache-Control"] = "private, no-store"
    entries = list_history(limit=limit)
    return {"success": True, "count": len(entries), "items": entries}


@router.post(
    "/undo/{batch_id}",
    summary="Atomically undo a previous edit, deletion, bulk upsert, or bulk replace batch",
)
def undo_archetype_translation_batch(
    response: Response,
    principal: AdminPrincipal,
    batch_id: str = Path(..., min_length=4, max_length=64),
    x_actor_name: Annotated[str | None, Header(alias="X-Actor-Name")] = None,
    x_actor_id: Annotated[str | None, Header(alias="X-Actor-Id")] = None,
) -> dict[str, Any]:
    response.headers["Cache-Control"] = "private, no-store"
    actor, token_id = _resolve_actor(principal, x_actor_name, x_actor_id)
    try:
        result = undo_batch(batch_id, actor=actor, token_id=token_id)
    except ArchetypeTranslationError as exc:
        raise _to_http_error(exc) from None
    return {"success": True, **result}
