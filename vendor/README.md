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
