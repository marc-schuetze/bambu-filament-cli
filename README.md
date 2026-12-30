# bambu

Command-line client for the Bambu Lab cloud: the **Filament Manager** spool
inventory that Bambu Studio and the Bambu Handy app show, your printers, and the
print history. Changes made with `bambu` appear in Studio and Handy immediately.

- spools grouped by filament and colour, or one per line with the AMS slot they sit in
- add spools by Bambu colour code (gradient colours included), edit every field, delete
- clean up manual entries once the real spool registered itself through its RFID tag
- subtract the filament of finished print jobs from manually added spools
- printers, live status (progress, layer, temperatures) and AMS trays, firmware
- print history: per month, per colour, per job, with the plate image
- slicer presets synced from Bambu Studio: list and delete

Every command accepts `--json`.

Python 3.12+, standard library only.

## Install

```sh
git clone https://github.com/marc-schuetze/bambu-filament-cli.git
cd bambu-filament-cli
./install.sh          # poetry install + ~/.local/bin/bambu
bambu login
```

`bambu login` asks for the account email and password, then for the code Bambu
mails you. Accounts created with Google or Apple sign-in have no password: leave
it empty. China-region accounts use `bambu login --region china`. The token is
stored in `~/.config/bambu-cli/.env` with mode 600 (`BAMBU_ENV_FILE` overrides the
path); `bambu` warns two weeks before it expires. `bambu doctor` checks the setup.

Colour names come from Bambu's colour catalogue: the copy a local Bambu Studio
keeps, otherwise the file from the Bambu Studio repository, cached for a week in
`~/.cache/bambu-cli/`. `BAMBU_COLOR_CODES` points at another copy.

## Usage

```console
$ bambu spools PLA
PLA Basic         Black                   6 spools (5 full)   5.71 kg
PLA Basic         Jade White              6 spools (5 full)   5.75 kg
PLA Matte         Ivory White             3 spools (3 full)   3.00 kg
...

$ bambu spools --list            # id, grams, source (ams = RFID, manual), slot, note
$ bambu spools --low 200         # nearly empty spools
$ bambu catalog jade             # find a colour code
10100  GFA00  PLA Basic            Jade White               #FFFFFFFF

$ bambu add 10100 -n 4 --note "order 2026-12-29" --dry-run
$ bambu add 10100 -n 4 --note "order 2026-12-29"
$ bambu set 31502182 --weight 350          # also --total --empty --color --colors --name ...
$ bambu rm 31502182
$ bambu dedup                    # show manual entries replaced by RFID spools; --apply deletes
$ bambu unslot 31502182          # release the AMS slot of a spool

$ bambu usage --since 2026-12-13           # plan: which spool each print used
$ bambu usage --apply                      # write the new weights
$ bambu usage --job 1644693869 --spool 31502997 --apply

$ bambu printers
$ bambu status --watch 60
My P2S           online   RUNNING
  Skadis holder
  14%, layer 25/217, 3h54 left (ETA 21:32)
  nozzle 219/220 C, bed 55/55 C
$ bambu ams
My P2S AMS A: 28% humidity, 38.7 C
  A1  PLA          #F72323             ?  manual  no inventory spool
  A2  PLA Basic    Jade White        71%  RFID    spool 30570101 (750 g)
$ bambu firmware --notes

$ bambu history                  # per month and per colour
$ bambu history --month 2026-12 --list
$ bambu history --show 1644693869 --cover plate.png

$ bambu presets                  # slicer presets synced to the cloud
$ bambu presets rm PFUS7411753ef41ea0 --dry-run
```

Bambu store invoices print the colour code in the variant line, for example
`Variant: Jade White (10100) / Filament with spool / 1kg`.

Spools that were already put into an AMS are registered through their RFID tag.
Check `bambu spools --list` for `ams` entries before adding the same spools by
hand. When a manually added spool goes into the AMS later, Bambu Studio may offer
to link it to the RFID spool; accept it. If the spool shows up twice anyway,
`bambu dedup` finds the manual entry: same filament and colour, still full, and
created before the RFID entry.

## Filament use

The printer keeps the remaining weight of RFID spools in the AMS up to date. Spools
added by hand stay at their weight until you change it. `bambu usage` goes through
the finished print jobs and assigns each AMS tray or external spool to a spool:

1. RFID spool in that tray: skipped, the printer tracks it.
2. Manual spool assigned to that tray: takes the filament.
3. Otherwise a manual spool with the tray colour (and the same filament, if the
   job names a Bambu one): the opened one if there is exactly one, else the oldest
   full one. Anything ambiguous is listed and not booked.

The first run needs `--since`; booked jobs are remembered in
`~/.local/state/bambu-cli/usage.json`, so run it from one machine only. Slot
assignments are only known as they are now, so check the plan before `--apply`.

## Limits

Bambu Lab does not document this API. The endpoints come from the
[open-bamboo-networking](https://github.com/ClusterM/open-bamboo-networking)
research notes and [OpenBambuAPI](https://github.com/Doridian/OpenBambuAPI), and
were checked against a live account with Bambu Studio 02.09.02.65; a Studio update
can change them. The client identifies itself as `bambu-filament-cli/<version>`.

- Live status and AMS data come from the cloud MQTT broker, read-only. If the
  broker refuses the connection, `status` falls back to an estimate from the print
  history.
- Filament use of aborted jobs is estimated from their runtime.
- A display name, once set on a spool, cannot be cleared again (the API rejects
  empty values).
- Login with an authenticator app (TOTP) and China-region SMS login are
  implemented but untested.
- Starting or stopping prints, the camera and timelapses are out of reach: they
  need signed printer commands or LAN access. `bambu` sends nothing to the printer
  but the request for a status report.

Not affiliated with Bambu Lab.

## Development

```sh
poetry install
.venv/bin/python -m unittest discover -s tests
```

## License

MIT
