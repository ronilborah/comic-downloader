# Comic Downloader

Search GetComics for several titles, pick issues by their covers in one browser tab, and download them together. Save a reading list to check for new issues whenever you want.

## Start the CLI

From this project folder on macOS or Linux, run:

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python cli.py
```

If the environment is already set up, only the last command is needed. On macOS you can also double-click `launch.command` to start in Terminal. On Windows use `.venv\Scripts\python.exe` for the install and launch commands.

## Pick issues from several titles

Choose **1  Search comics** (or press Enter), then enter:

```text
Hush, Dark Knights of Steel, Zatanna, Wonder Woman
```

The CLI opens one browser tab with covers from every search, grouped by search title. Click any mix of covers, click **Download Selected**, then **Confirm & Download** to send the whole batch to the CLI. Preset searches use the same picker.

As covers come into view, each card loads the listing’s description, explicit collected issues, and available edition details such as language, image format, year, and size. Expand a description to read it in full. Issue lists come from the source page.

Select a cover to reveal **Download source**, or change it beside the issue in the confirmation dialog. **Default (automatic)** uses the existing mirror order. An explicit choice applies only to that issue, including on retry. Buttons are grouped by edition when the page offers multiple scans or versions. Hosts marked **opens host** open in your browser on confirmation for you to finish there. The CLI records files it downloads successfully.

To choose in Terminal, press Enter there. Results appear under each search title, with one set of numbers across all titles. A listing that matches twice appears under its first matching search. Put a title containing a comma in double quotes, for example `"Batman, Incorporated", Zatanna`.

| At the selection prompt | What happens |
| --- | --- |
| `1,4-6,12` | Review these five issues and confirm one download batch. |
| `all` | Review every visible result, including previously downloaded files. |
| `new` | Review only matches missing from your download library. |
| `save Wednesday` | Save these search terms and settings as a preset. Continue picking issues. |
| `follow 1,12` | Name a preset for the series represented by those rows. Future issues in those series can match. |
| `q` | Leave this selection. |

A followed series uses the series name and volume when the listing supplies one. Use `follow` when a broad search such as Batman also returns related titles you don't read. A saved keyword search is useful for storylines such as Hush that can span series.

## Use a preset on new comic book day

Choose **2  Open a saved preset** to see your saved lists and open one by number. You can also enter `preset Wednesday` directly. Each run searches the current listings. A comic counts as downloaded while its history entry points to a nonempty file on disk. Moving or deleting the file makes the listing eligible for `new` again.

For the same workflow with flags:

```sh
# Create or replace a search preset and choose its download folder.
.venv/bin/python cli.py -s "Hush" "Dark Knights of Steel" "Zatanna" "Wonder Woman" --save-preset Wednesday -d ~/Comics

# Search again and pick issues by cover.
.venv/bin/python cli.py --preset Wednesday

# Download all missing matches immediately.
.venv/bin/python cli.py --preset Wednesday --new
```

Use `--all` to download every visible match immediately, including ones you already own. Quote multi-word titles on the command line. Each argument after `-s` is one literal title, and you can also repeat the flag. For example, `-s "Batman, Incorporated" -s "Wonder Woman"` searches for two titles.

## Settings and other commands

Downloads default to PDF in `./downloads`. At the main prompt, `settings` changes the folder, output format and issue-type filter for the session. A preset remembers these settings. With flags, `-d`, `-f`, and `--filter` override them for that run. Use `--filter single` for individual issues or `--filter collection` for collected editions.

| Command | Purpose |
| --- | --- |
| `--presets` | List preset names and search titles. |
| `--history` | Show recent downloads and filenames. |
| `--clear-history` | Clear the record used to identify downloaded issues. Comic files stay on disk. |
| `URL -d ~/Comics` | Download from a comic listing directly. |
| `--merge-folders FOLDER [FOLDER ...]` | Create issue PDFs from local folders of pages. |
| `--help` | Show all flags. |

Presets live in `~/.comic_downloader_presets.json` and download history in `~/.comic_downloader_history.json`. Earlier single-title presets retain their saved filters and download settings.

Interrupted transfers can resume when the host supports it. Failed PDF conversions keep the source archive. For original comic archives, use `-f native`. CBR extraction needs a RAR tool such as `unar` on macOS. JavaScript-only VikingFile mirrors use headless Chrome or Playwright Chromium.

## Tests

```sh
.venv/bin/python -m unittest discover -s tests
```

## License

MIT
