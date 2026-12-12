# Privacy policy — Omarchy Tasks

Omarchy Tasks is an open-source plugin for the Omarchy desktop that shows your Google Tasks on your own computer. It has no server, no analytics, and no account of its own.

## What it accesses

- With your permission, your **Google Tasks** (task lists and tasks), through the Google Tasks API, using only the `https://www.googleapis.com/auth/tasks` scope.
- Nothing else in your Google account.

## Where your data goes

- Your tasks travel only between your computer and Google (`accounts.google.com`, `oauth2.googleapis.com`, `tasks.googleapis.com`), over HTTPS.
- They are cached on your computer in `~/.cache/omarchy-tasks/`, and changes not yet sent wait in `~/.local/state/omarchy-tasks/`.
- Your sign-in (a Google refresh token) is kept in your computer's login keyring, or in a file only your user can read.
- Nothing is sent to the developer or to anyone else. Nothing is sold, shared, or used for advertising.

## Use of Google user data

The use of information received from Google APIs adheres to the [Google API Services User Data Policy](https://developers.google.com/terms/api-services-user-data-policy), including the Limited Use requirements. Task data is used only to display and edit your tasks in the plugin, at your request.

## Removing your data

Run `omarchy-tasks logout` to delete the stored sign-in, delete `~/.cache/omarchy-tasks` and `~/.local/state/omarchy-tasks`, and revoke access at <https://myaccount.google.com/permissions>.

## Contact

Open an issue at <https://github.com/sakshammjn/omarchy-tasks/issues>.
