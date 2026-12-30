# bambu

Command-line client for the Bambu Lab **Filament Manager**, the spool inventory
that Bambu Studio and the Bambu Handy app show. Changes made with `bambu` appear in
Studio and Handy immediately, and the other way round.

- list spools grouped by filament and colour, or one line per spool
- add spools by Bambu colour code, e.g. straight from a store invoice
- change remaining weight, note or colour; delete spools
- print history: jobs, aborted jobs, print time and filament use per month and colour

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
it empty. The token is stored in `~/.config/bambu-cli/.env` with mode 600
(`BAMBU_ENV_FILE` overrides the path). It is valid for about a year.

Colour names come from the colour catalogue Bambu Studio keeps in
`~/.config/BambuStudio/system/BBL/filament/filaments_color_codes.json`. Without a
local Bambu Studio, point `BAMBU_COLOR_CODES` at a copy of that file.

## Usage

```console
$ bambu spools PLA
PLA Basic         Black                   6 spools (5 full)   5.71 kg
PLA Basic         Jade White              6 spools (5 full)   5.75 kg
PLA Matte         Ivory White             3 spools (3 full)   3.00 kg
...

$ bambu spools --list            # id, grams, source (ams = RFID, manual), note
$ bambu catalog jade             # find a colour code
10100  GFA00  PLA Basic            Jade White               #FFFFFFFF

$ bambu add 10100 -n 4 --note "order 2026-12-29" --dry-run
$ bambu add 10100 -n 4 --note "order 2026-12-29"
$ bambu set 31502182 --weight 350
$ bambu rm 31502182

$ bambu history                  # per month and per colour
$ bambu history --month 2026-12 --list
```

Bambu store invoices print the colour code in the variant line, for example
`Variant: Jade White (10100) / Filament with spool / 1kg`.

Spools that were already put into an AMS are registered through their RFID tag.
Check `bambu spools --list` for `ams` entries before adding the same spools by
hand. When a manually added spool goes into the AMS later, Bambu Studio may offer
to link it to the RFID spool; accept, or the spool shows up twice.

## Limits

Bambu Lab does not document this API. The endpoints come from the
[open-bamboo-networking](https://github.com/ClusterM/open-bamboo-networking)
research notes and were checked against Bambu Studio 02.09.02.65; a Studio update
can change them. Filament use of aborted print jobs is estimated from their
runtime. Login with an authenticator app (TOTP) is implemented but untested.

Not affiliated with Bambu Lab.

## Development

```sh
poetry install
.venv/bin/python -m unittest discover -s tests
```

## License

MIT
