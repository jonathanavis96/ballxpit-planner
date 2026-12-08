# Security

The planner touches two things worth protecting: your save file and, through the optional helper, a program running on
your PC next to the game. If you find a way to make either do something it should not, please tell us privately first.

## Reporting a problem

- **Privately, on GitHub**: the repository's **Security** tab, **Report a vulnerability** (GitHub's private
  vulnerability reporting). Only the maintainer sees the report.
- If that button is not there, open an ordinary issue that says only "security contact, please" (no details), and the
  maintainer will reply with a private way to send them.

Please include what you did, what happened, and the helper version (shown in the web app when the helper is connected).
A fix ships as a new helper release, which the helper installs by itself
(see [helper/README.md](helper/README.md#updates)), and the report is credited in the release notes if you wish.

## What is in scope

- The helper (`helper/`, the `ballxpit-helper.exe` on the Releases page): it should answer only on `127.0.0.1`, only
  to the planner's own page, only with its token; it should write only the save fields and the two memory values
  listed in [What the helper touches](docs/safety-and-privacy.md#what-the-helper-touches); it should take an update
  only when it is signed with the project's release key.
- The site (<https://ballxpit.alldonesites.com>): it reads your save in the browser and should never upload it.
- The save writer (`tools/save_layout.py`, `tools/save_buy.py`, the engine's writer): it should refuse any change to a
  field outside its list.

## Supported versions

Only the latest helper release. The helper updates itself, so an older one is replaced the next time it starts.
