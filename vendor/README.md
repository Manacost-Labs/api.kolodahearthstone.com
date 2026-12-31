# Локальные Python-пакеты

`web_scraper_core-0.10.2-py3-none-any.whl` — транспортное ядро ParsesUnix
(MIT, лицензия внутри пакета). Раньше `requirements.txt` скачивал его из
GitHub-релиза; репозиторий ParsesUnix удалён, поэтому пакет хранится здесь.

Файл собран из тега `v0.10.2` (коммит `6c0820d`) и побайтно совпадает с
пакетом из удалённого релиза: SHA-256 тот же, что был закреплён раньше.
Сборка: CPython 3.12, `setuptools==82.0.1`, `SOURCE_DATE_EPOCH=1788566400`,
`uv build --wheel --no-build-isolation`.

`pip` ищет путь `./vendor/…` от текущего каталога, поэтому
`pip install -r requirements.txt` запускают из корня репозитория.

Новая версия: положить wheel сюда, обновить `SHA256SUMS`, путь в
`requirements.txt` и удалить старый файл. Сумму проверяют сборка Docker и
`tests/test_vendored_packages.py`.

Для API и панели нужен Pillow с исправлением GHSA-rr9w-vmjp-9cg9.
До стабильного 13.1.0 берём исходный код коммита
f1d7ae17507a9131ee5f7599dd045a6ef4d40e08 (лицензия MIT-CMU внутри).
Оставлены файлы сборки, исходники, лицензия и описание. Тестовые изображения
не входят в пакет. Обе команды установки запускайте из корня репозитория.
Для воспроизведения архива в пустом каталоге с GNU tar выполните

    d=pillow-13.1.0.dev0
    curl -fsSL https://github.com/python-pillow/Pillow/archive/f1d7ae17507a9131ee5f7599dd045a6ef4d40e08.tar.gz -o upstream.tgz
    echo 'df52016021bf423b62e56a09d5feb303d3ff429c320df4b2dbe7dff6bff25e05  upstream.tgz' | sha256sum -c -
    mkdir "$d"
    tar -xzf upstream.tgz --strip-components=1 -C "$d"
    tar --sort=name --mtime=@0 --owner=0 --group=0 --numeric-owner -cf - "$d"/{LICENSE,README.md,pyproject.toml,setup.py,MANIFEST.in,_custom_build,src} | gzip -n > "$d.tar.gz"
