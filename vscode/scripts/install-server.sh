#!/bin/sh
# Install citeditor-vscode.vsix into the VS Code Server of this machine (what Remote-SSH windows use), or into a local
# VS Code if its `code` command exists. Afterwards: "Developer: Reload Window" in VS Code.
set -e
cd "$(dirname "$0")/.."
VSIX="$PWD/citeditor-vscode.vsix"
CS=$(ls -td "$HOME"/.vscode-server/cli/servers/Stable-*/server/bin/code-server 2>/dev/null | head -1)
if [ -n "$CS" ]; then
  "$CS" --install-extension "$VSIX" --force
  echo "installed into the VS Code Server ($("$CS" --version | head -1)); reload the Remote-SSH window"
elif command -v code >/dev/null 2>&1; then
  code --install-extension "$VSIX" --force
  echo "installed into local VS Code; reload the window"
else
  echo "no VS Code Server or 'code' command found; install $VSIX via Extensions > ... > Install from VSIX" >&2
  exit 1
fi
