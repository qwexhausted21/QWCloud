# Развёртывание QWCloud

Менеджер `qwc.py` устанавливает каждый релиз в отдельный каталог с собственным Python-окружением, запускает Uvicorn на IPv4-loopback и сохраняет БД и пользовательские файлы при переключении версии. Команды выполняются обычным пользователем Linux; не требуются Docker, systemd и Node.js на целевом сервере.

## Подготовка на машине сборки

Из корня исходников:

```bash
umask 077
npm --prefix frontend ci
npm --prefix frontend run build
OUT=$(mktemp -d)
python3 deploy/qwc.py pack "$OUT/qwcloud.tgz"
cp deploy/qwc.py "$OUT/"
(cd "$OUT" && sha256sum qwc.py qwcloud.tgz > SHA256SUMS)
printf 'Перенесите файлы из %s\n' "$OUT"
```

Передайте три файла по доверенному SSH/SFTP-каналу в новый приватный каталог на сервере. Не используйте псевдотерминал для передачи бинарного архива. В архиве нет venv машины сборки, SQLite или пользовательского хранилища.

## Первая установка на сервере

В приватном интерактивном терминале, **из каталога с полученными файлами**:

```bash
export QWC_DEPLOY_ROOT="$HOME/.local/share/qwcloud-deploy"
QWC="$QWC_DEPLOY_ROOT/qwc.py"
(
  set -eu; umask 077
  sha256sum -c SHA256SUMS
  mkdir -p "$(dirname "$QWC_DEPLOY_ROOT")"
  mkdir -m 700 "$QWC_DEPLOY_ROOT"   # только новый корень установки
  cp qwc.py "$QWC"
  python3 "$QWC" install v0.1.0 qwcloud.tgz
  python3 "$QWC" bootstrap v0.1.0
  python3 "$QWC" activate v0.1.0
)
```

`bootstrap` запрашивает логин и пароль без эха, не передавайте пароль в командной строке. На установленном сервере bootstrap повторять не нужно. Если установка не завершилась, не удаляйте `data/`: проверьте сообщение менеджера. Для проверки свойств Linux-среды до развёртывания можно отдельно перенести `phone_probe.py`.

Менеджер использует собственные пути относительно `QWC_DEPLOY_ROOT`:

| Путь | Что хранится |
|---|---|
| `releases/<ID>/` | Backend, `frontend/dist`, изолированное `.venv` |
| `data/metadata.sqlite3`, `data/storage/` | Владелец и сессии, пользовательские файлы |
| `config.json` | Необязательные `port` и `max_upload_bytes`, права `0600` |
| `logs/service.log` | Журнал с ротацией около 256 КиБ и двумя резервными файлами |
| `run/`, `selection.json` | Данные процесса и выбор релиза |

По умолчанию backend слушает `127.0.0.1:8000`. Если нужен другой порт, до `activate` создайте приватный `config.json`, например `{"port":8080}`. При конфликте порта менеджер не должен останавливать посторонний процесс. [Настройка HTTPS](../README.md#https-и-доступ).

## Управление и проверка

В новом терминале `QWC="$HOME/.local/share/qwcloud-deploy/qwc.py"`. Для нестандартного корня каждый раз экспортируйте то же значение `QWC_DEPLOY_ROOT`.

```bash
python3 "$QWC" status
curl --fail http://127.0.0.1:8000/api/health
tail -n 50 "$(dirname "$QWC")/logs/service.log"
```

`python3 "$QWC" stop`, `python3 "$QWC" start` и `python3 "$QWC" restart` управляют службой без systemd. Фоновый запуск не гарантирует работу после перезагрузки ОС или принудительной остановки мобильной среды.

Для обновления соберите новый архив и проверьте его контрольную сумму на сервере. Укажите **новый** ID; не перезаписывайте старый каталог релиза. Например, задав `RELEASE` и `ARCHIVE`:

```bash
python3 "$QWC" install "${RELEASE:?новый ID релиза}" "${ARCHIVE:?путь к проверенному архиву}" &&
  python3 "$QWC" activate "$RELEASE" &&
  python3 "$QWC" status
```

`python3 "$QWC" rollback` возвращает предыдущий выбранный релиз, если он есть. Это переключение кода, не восстановление БД и не резервное копирование.

Для отдельной приёмки `qa_https.py --url … --pause-for-restart` проверяет приватный HTTPS в loopback/tailnet, создаёт временный каталог, передаёт 48 МиБ и предусматривает ручной перезапуск в согласованное окно. `sample_resources.py PID КАТАЛОГ_ХРАНИЛИЩА --seconds 30` выводит CSV с CPU процесса, RSS и дисковым пространством. Измеряйте на реальном сервере; локальный тест не является нагрузочной или длительной фоновой приёмкой.
