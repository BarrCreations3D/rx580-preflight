# RX 580 Vulkan Cheat Sheet + Preflight Checker

**Will it run on your card?** Find out before you download 14 GB of model.

Free pack for legacy AMD (Polaris / RX 580) local AI, from a $300 PC in
Manitouwadge, Ontario running a 30B model on a modded RX 580 16 GB.

## What's here

- **`rx580-vulkan-cheat-sheet.pdf`** — one page: VRAM math, field-tested
  `llama-server` launch lines, the dead-end map (ROCm / DirectML / ZLUDA /
  LM Studio on Polaris), and the five error messages that actually matter.
- **`preflight.py`** — zero-dependency Python 3 checker. Reads your GPU,
  VRAM, Vulkan device, AVX2, RAM and port 8080, gives a plain
  colour-coded verdict, plus a copy/paste summary for asking for help.
  No installer, no admin rights, no internet calls, writes zero files.
  Readable source — read it before you run it, that's the point.
- **`run-preflight.bat`** — double-click launcher for Windows.

## Run it

```sh
python preflight.py            # check your rig
python preflight.py --demo all # see 16 / 12 / 8 GB example verdicts
python preflight.py --gpu "Radeon RX 580 Series" --vram 16   # manual override
```

## Honest labels

- **16 GB tier: FIELD-TESTED** on the author's rig — Ember 30B Q3_K_M at
  8192 context (4096 with the optional LoRA), `-ngl 999 --jinja` on Vulkan.
- **12 GB / 8 GB: GUIDANCE**, marked guidance everywhere, until someone
  field-tests them. Run those tiers? Report what actually fits in the
  [free help group](https://www.facebook.com/groups/2023985389006815)
  and the sheet gets updated with real numbers.

## More

- Control Deck (the panel that runs all this): https://nickbarr3d.gumroad.com/l/control-deck
- Free help group: https://www.facebook.com/groups/2023985389006815
- Everything else: https://nickbarr3d.gumroad.com
- Support: barr.creations.mani@gmail.com

Free means free. Share it with anyone running old hardware.
