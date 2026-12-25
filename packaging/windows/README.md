# ContactsCraft Windows Packaging

- `package.ps1`: Builds the Vite frontend (`app/dist`), stages `bridge/` and `app/dist/` into `dist/windows/ContactsCraft/`, and creates a `ContactsCraft.cmd` launcher that stores its Python venv and local state under `%LOCALAPPDATA%\ContactsCraft`.
- `verify.ps1`: Verifies the staged `dist/windows/ContactsCraft/` bundle contents.
