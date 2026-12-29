[Українська](control.md) · **English**

# Changing inverter settings

> Writing has been tested only on a simulated inverter, not on a real one yet.

A wrong setting can cut power to your home or damage the battery. Turn writing on only if you understand the setting you are changing. Permission is given in `config.json` on the gateway computer, and the gateway then has to be restarted:

    "writes_enabled": true,
    "write_model": "TriP2-LB-3P",
    "write_allow": ["ac_charge"]

- `write_model` confirms that you have exactly the model on which the register map was checked. With any other model the gateway only reads. A TriP2 of another power has not been tried and may be taken for the 15K, while the limits here are meant for 15 kW: do not turn writing on for it.
- `write_allow` lists what may be changed: the groups `ac_charge` (grid charging), `limits` (battery limits), `charge_first` (battery first), `forced_discharge` (forced discharge), or the numbers of single registers from the same groups. A group opens only its own settings, and no number opens a register outside this list.

After that, **System → Control** lets you change what is allowed. It asks for the password again and opens access for 15 minutes. This works at home and through Tailscale; from the public address (Tailscale Funnel) the page is view-only, even with the password. Every write goes through [`control.py`](../gateway/luxlocal/control.py):

- before writing, the value is read again, and if it has already changed, the write is cancelled;
- the limits come from a short list, [`editable.py`](../gateway/luxlocal/editable.py), and the register map; the grid code, the clock and other dangerous registers are always blocked;
- in registers made of flags (H21, H120) only the allowed bits change, so the inverter or EPS cannot be switched off from here;
- after writing, the value is read back: that decides whether the write worked, even when the answer of the inverter got lost; an unconfirmed write is not repeated;
- the change goes to a log together with the previous value, and one button restores it.

Programs on the same computer can write through `POST /api/control/write` with the token from `gateway/data/local.token`.

See also: [charge automation](automation.en.md).
