# QWCloud v0.1.0

Лицензия: [MIT](LICENSE).

QWCloud — персональное файловое облако для одного владельца. Файлы хранятся в обычном каталоге Linux, а не в базе данных. Ими можно управлять из браузера на компьютере или смартфоне. Сервер подходит для ARM64 и не требует Docker, systemd или отдельного Node.js-процесса для раздачи интерфейса.

## Интерфейс

![Панель управления QWCloud](docs/images/dashboard.png)

## Возможности

- Вход по паролю, серверные сессии, выход с отзывом сессии. Публичной регистрации нет.
- Список и сетка, навигация по каталогам, рекурсивный поиск по имени, сортировка и просмотр метаданных.
- Загрузка нескольких файлов с прогрессом и отменой, drag-and-drop и потоковое скачивание.
- Создание папок, переименование, копирование, перемещение и удаление с подтверждением. Поддерживаются Unicode-имена и массовые операции. **Корзины нет.**
- Обзор состояния сервера, архитектуры и занятого/свободного места на диске.

**Стек:** React, TypeScript и Vite; Python, FastAPI и Uvicorn; SQLite для владельца и сессий. Файловое дерево остаётся источником истины.

## Системные требования

- Linux, Python 3.11+ с `venv`, `pip`, `sqlite3` и TLS. Для Linux-среды на Android используйте приватное хранилище приложения, не общую память телефона.
- Локальная файловая система с `dir_fd`, `O_NOFOLLOW`, `flock` и `renameat2(RENAME_NOREPLACE)`. При отсутствии безопасной операции публикации сервер откажет, а не перезапишет объект. Возможности среды можно проверить через `python3 deploy/phone_probe.py`.
- Для сборки интерфейса: Node.js 20.19+ ветки 20 либо 22.12+ и npm (например, Node.js 24 LTS). На сервере Node.js не нужен, если готовая сборка перенесена с другой машины.

## Установка и первый запуск

Выполните из корня проекта в Bash. Размещайте БД и каталог файлов **вне исходников**, а БД — также вне файлового хранилища. На общем компьютере используйте отдельную непривилегированную учётную запись ОС.

```bash
npm --prefix frontend ci
npm --prefix frontend run build
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt

umask 077
export QWC_DB_PATH="$HOME/.local/share/qwcloud/metadata.sqlite3"
export QWC_STORAGE_DIR="$HOME/.local/share/qwcloud/storage"
read -rp 'Логин владельца: ' QWC_OWNER_USERNAME
read -rsp 'Пароль владельца: ' QWC_OWNER_PASSWORD; printf '\n'
export QWC_OWNER_USERNAME QWC_OWNER_PASSWORD
.venv/bin/python -m uvicorn backend.main:app --host 127.0.0.1 --port 8000 --no-access-log
```

Для остановки в терминале нажмите `Ctrl+C`. Перед последующим запуском с той же БД выполните `unset QWC_OWNER_USERNAME QWC_OWNER_PASSWORD` и повторите команду Uvicorn. Переменные первоначального входа не сбрасывают пароль существующего владельца. Для фоновой установки с командами `start`, `stop`, `restart`, `status` и `rollback` см. [руководство по развёртыванию](deploy/README.md).

### Переменные окружения

| Переменная | Назначение | По умолчанию |
|---|---|---|
| `QWC_DB_PATH` | SQLite с учётной записью и хешами токенов сессий | `$HOME/.local/share/qwcloud/metadata.sqlite3` |
| `QWC_STORAGE_DIR` | Корень файлового хранилища | `$HOME/.local/share/qwcloud/storage` |
| `QWC_OWNER_USERNAME` | Логин для инициализации пустой БД | Нет |
| `QWC_OWNER_PASSWORD` | Пароль для инициализации пустой БД | Нет |
| `QWC_MAX_UPLOAD_BYTES` | Максимальный размер **одного** файла | `1073741824` (1 ГиБ) |

[`.env.example`](.env.example) — шаблон, а не автоматически загружаемый файл. Если используете `.env`, ограничьте права до `0600` и не публикуйте его.

## HTTPS и доступ

Оставьте Uvicorn на `127.0.0.1:8000`. В своём HTTPS reverse proxy направьте **все** запросы (`/`, `/assets/`, `/api/`) на `http://127.0.0.1:8000`, используя доверенный сертификат для имени сервера. Пример для уже настроенного Caddy в том же сетевом пространстве (замените зарезервированное имя своим):

```caddyfile
cloud.example.com {
    reverse_proxy 127.0.0.1:8000
}
```

Для личного облака ограничьте доступ к прокси частной сетью или VPN. Можно использовать уже существующий прокси вместо Caddy. Учтите его лимиты и тайм-ауты для больших файлов. Не отключайте проверку TLS, флаг `Secure` сессионной cookie и не разрешайте произвольный CORS. Проверка: `curl --fail https://cloud.example.com/api/health` должна вернуть `{"status":"ok"}`. Интерфейс открывается на `/`.

## REST API

`POST /api/auth/login` принимает JSON `{"username":"…","password":"…"}` и устанавливает `HttpOnly`, `Secure`, `SameSite=Strict` cookie. `POST /api/auth/logout` принимает `application/json` (например, `{}`) и отзывает сессию. Из системных маршрутов только `GET /api/health` публичен; `GET /api/system` требует входа.

Все операции `/api/files` требуют действующей cookie. Для файловых `POST` и `DELETE` передавайте `X-QWC-CSRF: 1`. Пути относительны корню хранилища; пустая строка обозначает корень. Символические ссылки не разыменовываются.

| Метод | Путь | Параметры |
|---|---|---|
| GET | `/api/files` | `path` — каталог |
| GET | `/api/files/meta` | `path` — объект |
| GET | `/api/files/search` | `path`, `q` — поиск в дереве каталога |
| GET | `/api/files/download` | `path` — скачать вложение |
| POST | `/api/files/mkdir` | JSON: `path` |
| POST | `/api/files/upload` | query `path`; multipart, до 128 полей `file` |
| POST | `/api/files/rename` | JSON: `path`, `name` |
| POST | `/api/files/copy`, `/api/files/move` | JSON: `path`, `destination` (полный новый относительный путь) |
| DELETE | `/api/files` | `path` — удалить файл или каталог с содержимым |

При конфликте имени API возвращает `409` без замены файла; при превышении лимита — `413`, при нехватке места — `507`.

## Разработка и проверки

При работающем локальном Uvicorn запустите `npm --prefix frontend run dev`. Vite слушает `127.0.0.1:5173` и проксирует `/api` на порт 8000. Для доступа с других устройств используйте HTTPS, а не dev-сервер.

```bash
npm --prefix frontend run typecheck
npm --prefix frontend run build
.venv/bin/python -m unittest discover -s tests -v
```

Backend-тесты используют временные данные. Для локальной проверки передачи 48 МиБ через TLS с перезапуском: `.venv/bin/python deploy/qa_https.py --self-test` (нужен `openssl`). Дополнительный браузерный сценарий в `tests/browser/` запускается после сборки через `tests/browser/run.py` с `node tests/browser/check.cjs`; требуется Chromium и доступный из Node.js модуль `playwright-core`.
