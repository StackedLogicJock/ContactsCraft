# ContactsCraft Linux Packaging

- `package.sh`: Builds `app/dist`, stages `bridge/` and `app/dist/` into `dist/linux/ContactsCraft/`, creates the `contactscraft` launcher (storing venv/state under `${XDG_DATA_HOME:-$HOME/.local/share}/ContactsCraft`), and builds `dist/linux/ContactsCraft-<version>-linux.tar.gz`.
- `verify.sh`: Verifies the staged bundle, `.desktop` file, and AppStream metadata.
