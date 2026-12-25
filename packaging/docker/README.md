**Українська** · [English](README.en.md)

# Docker: Linux, Raspberry Pi, NAS

Потрібні 64-бітна система (amd64 або arm64) і Docker із Compose. Комп'ютер має бути в тій самій мережі, що й донгл.

## Встановлення

З репозиторію:

    docker compose -f packaging/docker/compose.yaml up -d --build

З готового архіву, який лежить поруч із `compose.yaml` (файл для Raspberry Pi закінчується на `arm64`, для ПК і більшості NAS на `amd64`):

    docker load -i lux-local-docker-arm64.tar.gz
    docker compose up -d --no-build

Команди нижче написані для архіву. З репозиторію додавайте до них `-f packaging/docker/compose.yaml`.

## Перший вхід

1. Подивіться одноразовий код: `docker compose exec lux-local cat /data/data/setup.code`. Він є і в журналі.
2. З телефона чи ПК у домашній мережі відкрийте `https://<адреса цього комп'ютера>:48891`. Браузер один раз попередить про сертифікат: шлюз створює його сам.
3. Введіть код і придумайте пароль. Далі сторінка допоможе знайти донгл і перевірить зв'язок. Потрібні серійні номери донгла й інвертора.

На самому комп'ютері дашборд відкривається і без коду: http://127.0.0.1:48890.

Далі: [що робити після встановлення](../../docs/guide.md#2-підключіть-інвертор).

## Щоденна робота

| Що | Команда |
|---|---|
| Журнал | `docker compose logs -f` |
| Зупинити | `docker compose stop` |
| Оновити | завантажити новий архів (`docker load`) або код, тоді `docker compose up -d` (з кодом ще `--build`) |
| Забути пароль | `docker compose exec lux-local rm /data/secrets/auth.json`, тоді `docker compose restart` і новий код, як під час першого входу |
| Скопіювати всі дані | `docker compose stop`, тоді `docker compose cp lux-local:/data ./копія` і `docker compose start` |
| Видалити, лишивши дані | `docker compose down` |

- **Не використовуйте `docker kill` і `docker rm -f`.** Донгл приймає одне з'єднання і після вбитого шлюзу може нікого не пускати, доки його не перезапустити. Звичайна зупинка закриває з'єднання.
- `docker compose down -v` видаляє й історію.
- Годинний пояс за замовчуванням київський. Інший задайте у файлі `.env` поруч із `compose.yaml`: `TZ=Europe/Warsaw`.
- Замість тому можна взяти папку: `./data:/data`. Вона має належати користувачу 1000: `sudo chown 1000:1000 data`.
- Не відкривайте порт 48891 в інтернет на роутері. Для доступу ззовні візьміть VPN, наприклад [Tailscale](../../docs/access.md).
- Не замінюйте `network_mode: host` на `ports: 48890:48890`: порт 48890 без шифрування, і вся домашня мережа вважалася б цим комп'ютером.
- У Docker Desktop для Windows і Mac мережу хоста треба ввімкнути в налаштуваннях (Resources, Network). Для Windows простіше взяти [встановлювач](../windows/README.md).
