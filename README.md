# Tasks

[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE) ![Omarchy plugin](https://img.shields.io/badge/Omarchy-shell%20plugin-informational)

Your **Google Tasks** as a bar panel for the [Omarchy](https://omarchy.org) shell, beside Wi-Fi, Bluetooth and Power. It syncs both ways with the Google Tasks app on your phone and at tasks.google.com. It takes its colors, font and motion from the live Omarchy theme.

## What it does

- A checklist icon on the bar with the number of open tasks, in the urgent color when one is overdue. Hover for open / overdue / due today.
- Click it, or press **`SUPER + ALT + D`**, and the panel grows out of the icon with the add field focused: type a task, press Enter.
- End a task with `@today`, `@tomorrow`, `@fri`, `@12-24` or `@2027-01-15` to give it a due date. A pill shows the date as you type.
- Every list in your Google account, with subtasks indented under their parent, notes shown under the title, and due dates as pills (red when overdue).
- Complete, uncomplete, edit, delete, and clear completed tasks; show or hide completed ones.
- **Works offline.** Changes apply instantly and are queued; they are sent to Google, in order, as soon as it can be reached. A small sync mark sits next to anything not on Google yet.
- Pulls from Google when the panel opens, every minute while it is open, and every 10 minutes in the background (configurable, can be turned off) so the count on the bar follows what you do on your phone.

## Keys

With the add field focused (when the panel opens):

| Key | Action |
| --- | --- |
| type, `Enter` | add the task (to the top of the list, like Google does) |
| `@when` at the end | due date: `@today` `@tom` `@mon`…`@sun` `@12-24` `@2027-01-15` `@none` |
| `↓` | move into the list |
| `Ctrl+H` | show / hide completed |
| `Ctrl+R` | sync now |
| `Tab` / `Shift+Tab` | next / previous bar panel (Audio, Wi-Fi, Power…) |
| `Esc` | clear the field, then close |

In the list:

| Key | Action |
| --- | --- |
| `↑` `↓` / `j` `k` | move (`↑` from the top goes back to the field) |
| `Space` / `Enter` | complete / uncomplete |
| `e` | edit the title and date (the date shows as `@YYYY-MM-DD`; change or delete it) |
| `x` / `Delete` | delete, after confirming (`Enter`/`y` yes, `Esc`/`n` no) |
| `←` `→` / `h` `l` | previous / next list |
| `c` | show / hide completed |
| `C` | delete every completed task in this list, after confirming |
| `r` | sync now |
| `o` | open tasks.google.com |
| `a`, `i`, `n` or `/` | back to the add field |
| `Esc` | close |

Mouse: click the circle to complete, double-click a task to edit it, right-click to delete it, click a list's name to switch. Right-click the bar icon to sync now.

## Install

```bash
git clone https://github.com/sakshammjn/omarchy-tasks.git ~/Projects/omarchy-tasks
cd ~/Projects/omarchy-tasks
./install.sh --bind
```

This links the folder into `~/.config/omarchy/plugins/saksham.tasks`, links `~/.local/bin/omarchy-tasks`, enables the plugin, puts the icon on the bar before the volume icon, and adds the `SUPER + ALT + D` keybind to `~/.config/hypr/bindings.lua`. Without `--bind` it prints the line to add yourself:

```lua
o.bind("SUPER + ALT + D", "Tasks", { panel = "saksham.tasks" })
```

If the icon does not appear, run `omarchy restart shell` once (the shell only finds new plugin files when it starts).

Move the icon with `omarchy bar move saksham.tasks --section tray` (into the tray drawer) or `--before omarchy.network`.

## Connect your Google account (once, about three minutes)

Google does not let apps share an OAuth client for personal use, so the plugin talks to Google Tasks with your own. It is free.

1. Create a project at <https://console.cloud.google.com/projectcreate> (any name, e.g. `omarchy-tasks`).
2. Enable the **Google Tasks API**: <https://console.cloud.google.com/apis/library/tasks.googleapis.com>.
3. **Google Auth Platform → Branding**: fill in an app name and your email. **Audience**: user type *External*, add your own Google address as a test user, then press **Publish app** so it is *In production*.
   Otherwise Google signs you out every 7 days. Signing in will show an "unverified app" warning; it is your own app, choose *Advanced → Continue*.
4. **Clients → Create client → Desktop app → Create**, then **Download JSON**.
5. Run:

   ```bash
   omarchy-tasks setup ~/Downloads/client_secret_XXXX.json
   ```

   Your browser opens; sign in and allow access to Google Tasks. The panel fills in.

The **Set up** button in the panel opens a terminal that walks you through the same steps.

## Settings

In `~/.config/omarchy/shell.json`, on the `saksham.tasks` bar entry:

| Setting | Default | |
| --- | --- | --- |
| `refreshMinutes` | `10` | background pull interval; `0` turns background syncing off (the panel still syncs when opened) |
| `showCount` | `true` | the open-task count next to the icon |

```bash
omarchy bar set saksham.tasks refreshMinutes 5
omarchy bar set saksham.tasks showCount false --json
```

## Command line

`omarchy-tasks` is `tasks.py`; every command prints one JSON line.

```
omarchy-tasks setup [client_secret.json]   store your OAuth client, then sign in
omarchy-tasks auth                         sign in again
omarchy-tasks logout                       forget the stored tokens
omarchy-tasks sync                         send queued changes, pull everything
omarchy-tasks status
omarchy-tasks add <list-id> <title> [YYYY-MM-DD]
omarchy-tasks toggle|delete <list-id> <task-id>
omarchy-tasks edit <list-id> <task-id> <title> [YYYY-MM-DD|-]
omarchy-tasks clear <list-id>
```

## Privacy and where things live

- Requests go only to `accounts.google.com`, `oauth2.googleapis.com` and `tasks.googleapis.com`, over HTTPS, asking only for the `tasks` scope.
- The **refresh token** is stored in your login keyring (gnome-keyring, via `secret-tool`); if no keyring is available, in `~/.local/state/omarchy-tasks/refresh_token` with mode 600.
- Your OAuth client: `~/.config/omarchy-tasks/client.json` (mode 600). Short-lived access token, offline queue: `~/.local/state/omarchy-tasks/`.
- Your tasks are cached in `~/.cache/omarchy-tasks/tasks.json`, which is what the panel reads.
- Background syncing is a pull every `refreshMinutes`; set it to `0` to turn it off.
- Everything from Google is validated and size-limited before it is cached, and the panel renders all of it as plain text.

To remove it: `omarchy-tasks logout`, then `./install.sh --uninstall`, and revoke access at <https://myaccount.google.com/permissions> if you like.

## How syncing works

`tasks.py` (Python standard library only) is the only thing that talks to Google. A change from the panel is applied to the cache and appended to a queue straight away, so the panel updates instantly, then a background `flush` sends the queue to Google in order. A task added offline gets a temporary id that is swapped for Google's once it is sent. `sync` sends the queue, pulls every list, and re-applies anything still queued on top of what Google returned, so nothing you did offline is lost when your phone's changes come in. Google is the source of truth: a change to a task that was deleted elsewhere is dropped.

## Development

```bash
node --test tests/                        # Model.js: ordering, due dates, @when parsing
python3 -m unittest discover -s tests     # tasks.py: sync, offline queue, ids, validation (fake Google)
omarchy plugin validate .
omarchy agent look plugin .               # render the bar icon
```

## Privacy

See [PRIVACY.md](PRIVACY.md).

## License

MIT
