## Українською

**Нове у 0.1.1:** шлюз сам шукає донгл у домашній мережі, під час першого налаштування і тоді, коли роутер дав донглу іншу адресу. Серійні номери, як і раніше, вводите ви. Пошук перевірено на справжньому донглі: шлюз, запущений із неправильною адресою, знайшов його. **Ще не перевірено** справжню зміну адреси роутером і мережу, де є інший пристрій із таким самим відкритим портом.

**Застосунок для Android** лежить у [випуску v0.1.0](https://github.com/Olegever/lux-local/releases/tag/v0.1.0), у цьому випуску його немає. Йому потрібен увімкнений шлюз.

**Встановлювач для Windows 10 або 11 (64 біти):** файл `LuxLocal-Setup-….exe` нижче. [Як встановити](https://github.com/Olegever/lux-local/blob/main/packaging/windows/README.md).

- Файл **не підписаний**, тому Windows може показати синє попередження: «Докладніше», потім «Усе одно виконати».
- Встановлювач перевірено лише автоматично на GitHub, з імітацією донгла. **На звичайному ПК з Windows 10 чи 11 його ще не пробували.**
- Це рання версія. Карту регістрів перевірено лише на TriP2-LB-3P 15K.

## In English

**New in 0.1.1:** the gateway finds the dongle in the home network by itself, on first setup and when the router gives the dongle another address. You still type the serial numbers. The search has been tried on a real dongle: a gateway started with a wrong address found it. **Not tried yet:** a real address change made by a router, and a network with another device that has the same port open.

**The Android app** is in [release v0.1.0](https://github.com/Olegever/lux-local/releases/tag/v0.1.0), not in this one. It needs a running gateway.

**Installer for 64-bit Windows 10 or 11:** the `LuxLocal-Setup-….exe` file below. [How to install](https://github.com/Olegever/lux-local/blob/main/packaging/windows/README.en.md).

- The file is **not signed**, so Windows may show a blue warning: **More info**, then **Run anyway**.
- The installer has only been tested automatically on GitHub, with a simulated dongle. **Nobody has tried it on an ordinary Windows 10 or 11 PC yet.**
- This is an early version. The register map is checked on a TriP2-LB-3P 15K only.
