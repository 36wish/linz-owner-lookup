# LINZ Owner Lookup

Look up New Zealand property titles by owner name, company or street address, and see everyone who owns them. It runs in the terminal and uses live data from the [LINZ Data Service](https://data.linz.govt.nz/).

## Setup

1. Install [Python 3](https://www.python.org/downloads/). No other packages are needed.
2. Create an API key in your LINZ Data Service account. The key needs access to the three datasets listed under [Data](#data).
3. Save the key in a file called `key.txt` next to `owner_lookup.py`, or set it as the `LINZ_KEY` environment variable. If both are set, the environment variable is used.

`key.txt` is in `.gitignore`. Keep your key out of the repository.

## Interactive use

On Windows, double-click `start.bat`. Or run:

```
python owner_lookup.py
```

1. Choose **Person**, **Company** or **Address** with Left/Right and fill in the fields.
2. Move to **[ Search ]** and press Enter.
3. Pick a property and press Enter to see its details and all of its owners.
4. Pick an owner and press Enter to find other properties under that name.

| Key | Action |
| --- | --- |
| Up / Down | Move |
| Left / Right | Change an option in the form |
| PgUp / PgDn, Home / End | Move through long lists (Windows only) |
| Enter | Next field, search or open |
| Esc | Go back, or quit from the form |

If you set **Output** to JSON, results are printed instead of shown as a list to pick from.

## Command line

```
python owner_lookup.py --surname Smith --first John
python owner_lookup.py --company "Example Holdings"
python owner_lookup.py --address "12 Example Street, Wellington"
python owner_lookup.py --title NA1A/1
```

| Option | Meaning |
| --- | --- |
| `--surname` | Owner's surname (whole surname) |
| `--first` | Start of the owner's first names; use with `--surname` |
| `--company` | Any part of a company name |
| `--address` | Street address |
| `--title` | Title number; lists all of its owners |
| `--limit` | Maximum owner entries or addresses to match (default 1000; the form starts at 100) |
| `--no-address` | Skip address lookups, which is faster |
| `--json` | Print JSON |

## Address search tips

- Upper or lower case, commas and macrons don't matter, and common short forms such as `Rd`, `St` and `Cres` work.
- A street number must match exactly. Searching for `12 Example St` also finds units such as `2/12 Example Street`.
- You can leave out the number to search a whole street.

## Limits

- **Names are not identities.** Owner searches match on name only, so different people with the same name appear together.
- **Results can be cut off.** There is no warning when a search reaches the limit. Raise it for common names or long streets.
- **Apartment buildings return every unit.** Unit titles in a building share one land outline, so an address search finds them all. Rows are labelled with the unit, and the unit you typed is listed first.
- **Owner counts can differ.** The number of owner entries may not match the count on the title record. Every entry is shown, including repeated names.
- **Some titles have no address.** The legal description is shown instead.

## Data

| Dataset | LINZ ID |
| --- | --- |
| NZ Property Titles Owners List | `table-51564` |
| NZ Property Titles | `layer-50804` |
| NZ Addresses | `layer-123113` |

The owners list contains personal information. Check the licence on each dataset's LINZ page before you use, store or share results.
