# Updates

Installed copies notice new versions by themselves and install them only when the runner asks.

## How it works

1. **Check.** Each sync asks GitHub for `engine/VERSION` on the runner's channel, at most once every 20 hours. If it's newer than `.claudromos/VERSION`, it also fetches `CHANGELOG.md` and keeps the bullets of every version in between.
2. **Notice.** The result goes to `.claudromos/update.json`, `status.json` (`update`) and a banner on the dashboard. The coach mentions it in the weekly review.
3. **Approve.** The runner runs the installer's `update` option, or tells the coach, which creates `.claudromos/update-request` and touches the trigger. The next sync installs it.
4. **Install** (`engine/update.py`):
   - download the channel's zip, check that it's complete and that its Python compiles on this computer
   - copy the current engine to `.claudromos/previous/`
   - replace the engine, tools, dashboard template, installers and coach files
   - build the dashboard with the new version; if that fails, put the old one back and show the reason in the banner

Never touched: activities, weight, health, `athlete.md`, `journal.csv`, `config/`, the key, the sync settings, the Python environment and the schedule. `README.md` and `AGENTS.md` in the data folder are refreshed unless the runner removed the marker on their first line.

## Channels

`channel main` (the default) follows the stable branch, `channel dev` the development branch, `channel off` stops the checks.

## Releasing a version

1. On `dev`, raise `engine/VERSION` and add a `## x.y.z (date)` section to `CHANGELOG.md`, in words a runner understands. Without a higher version number nobody is told about the change.
2. Run `python3 -m unittest discover tests`.
3. Push `dev`. Copies on the dev channel see it within a day.
4. Fast-forward `main` to `dev`. Everyone else sees it within a day.

An update can't change the sync schedule or add a Python package. If a version needs either, say in its changelog that the installer has to be run again from a fresh download.

Anyone who can push to `main` can put code on every runner's computer once they approve the update, so keep push access tight.
