## Українською

**Нове у 0.1.2.** Якщо маєте 0.1.1, варто оновитися.

- **Зависання донгла.** Коли донгл замовкав, шлюз міг тримати з ним одразу два з'єднання, а донгл приймає лише одне. Це виправлено. Донгл і далі може замовкати, тоді шлюз під'єднується знову, а в журнал пише, чи відповідав донгл на ping.
- **Надійніший запуск.** Пошкоджений файл більше не зупиняє шлюз, а повний диск не виглядає як втрата зв'язку з донглом.
- **Безпечніше керування** (як і раніше, вимкнене). Ваші значення заряду повертаються, коли автоматика вимикається. З публічної адреси в інтернеті можна лише дивитися.
- **Нова схема на «Зараз»:** намальоване обладнання, окремий провід на кожну фазу і CT на вводі мережі. Видно, на скільки вистачить батареї без мережі і скільки вона встигне зарядитися вночі.
- **Новий вигляд сторінок** і прогноз сонця на весь день поруч із тим, що обіцяли вчора.
- Сторінка швидше відкривається на телефоні.

Якщо ви переносили базу даних на інший інвертор: тепер інший серійний номер потребує окремої теки `LUXLOCAL_HOME`.

**Застосунок для Android** лежить у [випуску v0.1.0](https://github.com/Olegever/lux-local/releases/tag/v0.1.0), у цьому випуску його немає. Йому потрібен увімкнений шлюз.

**Встановлювач для Windows 10 або 11 (64 біти):** файл `LuxLocal-Setup-….exe` нижче. [Як встановити](https://github.com/Olegever/lux-local/blob/main/packaging/windows/README.md).

- Файл **не підписаний**, тому Windows може показати синє попередження: «Докладніше», потім «Усе одно виконати».
- Встановлювач перевірено лише автоматично на GitHub, з імітацією донгла. **На звичайному ПК з Windows 10 чи 11 його ще не пробували.**
- Це рання версія. Карту регістрів перевірено лише на TriP2-LB-3P 15K.

## In English

**New in 0.1.2.** If you run 0.1.1, it is worth updating.

- **Dongle hangs.** When the dongle went silent, the gateway could hold two connections to it at once, and the dongle takes only one. This is fixed. The dongle may still go silent; the gateway then reconnects and logs whether the dongle answered ping.
- **Sturdier start.** A damaged file no longer stops the gateway, and a full disk no longer looks like a lost dongle.
- **Safer control** (still off by default). Your own charge values come back when the automation is switched off. From a public internet address the dashboard is view only.
- **New scheme on "Now":** drawn equipment, a wire for each phase and the CT on the grid input. It shows how long the battery lasts without the grid and how full it will be after the night charge.
- **New look of the pages**, and the solar forecast for the whole day beside what was forecast yesterday.
- The page opens faster on a phone.

If you reused one database for another inverter: another serial number now needs its own `LUXLOCAL_HOME` folder.

**The Android app** is in [release v0.1.0](https://github.com/Olegever/lux-local/releases/tag/v0.1.0), not in this one. It needs a running gateway.

**Installer for 64-bit Windows 10 or 11:** the `LuxLocal-Setup-….exe` file below. [How to install](https://github.com/Olegever/lux-local/blob/main/packaging/windows/README.en.md).

- The file is **not signed**, so Windows may show a blue warning: **More info**, then **Run anyway**.
- The installer has only been tested automatically on GitHub, with a simulated dongle. **Nobody has tried it on an ordinary Windows 10 or 11 PC yet.**
- This is an early version. The register map is checked on a TriP2-LB-3P 15K only.
