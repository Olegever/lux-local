[Українська](automation.md) · **English**

# Charge automation

Both parts are off at first and have three modes: **Off**, **Advice only** (just a record in the event journal; works without permission to write) and **Automatic**. Start with advice and watch for at least a week whether it makes sense.

## Charging by grid voltage

Changes only H66, the grid charging power.

- When the lowest phase stays below the set voltage for over 30 seconds, or the current reaches 90 % of the breaker, the power goes down one step.
- When the voltage has been good for 10 minutes in a row, it goes back up one step.

## Night charging

Changes only H67, the charge limit, once a day, half an hour before charging window 1.

It works out by the hour how much the sun will give, how much the home will use (average of 14 days) and how much of that the battery will cover. Then it picks the highest charge at which all the solar still fits, but never below the reserve you set.

**Where the solar forecast comes from**

- The clouds come from [Open-Meteo](https://open-meteo.com/), free for non-commercial use. It only gets the location rounded to 0.1°.
- The forecast is the mean of three weather models: Open-Meteo's choice for your location, the European ECMWF and its machine learning version (AIFS).
- What your roof makes of it, the gateway learns by itself. It compares the day-ahead forecasts of 30 days with what the panels gave, so tilt, shade and the usual forecast error are already included. You can enter the panel power and tilt; then the forecast is more accurate from the first days.
- The rest of today is corrected by what the panels gave in the last full hour. The page "Now" shows the whole day (what the panels gave plus what is still to come) and beside it what was forecast the evening before.
- Without a forecast it uses the average of the last 3 days. If that is missing too, the battery is charged to the highest value you set.

**How to check it.** Every evening between 18:00 and 21:00 the gateway writes down the forecast for tomorrow, so that it can later be compared fairly with the measured value or with another service. It also stores what four more weather models said that evening; they do not affect the advice. The page shows the plan for the next night and how the forecast turned out, and the Now page shows how much solar is still to come today and tomorrow.

## Safeguards

The automation only borrows these two settings. Before the first write it remembers what was there, and it puts that back:

- when you switch it off or to advice;
- when the night window ends (charge level H67);
- when the gateway is stopped properly; after a crash or a forced stop, once it runs again and the change is no longer needed.

If somebody else has changed the value in the meantime, it stays: the charge limit then switches to advice. If the inverter's answer gets lost, the gateway reads the register again and trusts what is really there. If the inverter did not take a change, or three writes in a row got no answer, the automation switches to advice and warns you.

It makes at most 60 writes a day, 10 of them kept for the night charge; restoring the usual values is never held back by this limit. When the limit is reached, the event log says so.

**While the gateway is not running, nothing can be restored.** After a crash, a power cut of the computer or a lost link the inverter keeps the last value written. So choose a "Minimum power" and an "At least to" with which the home gets through a night without the gateway.

> Writing and automation have been tested only on a simulated inverter, not on a real one yet.

How to allow writing: [Changing inverter settings](control.en.md).
