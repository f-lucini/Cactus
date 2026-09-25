// Baked into the tools image (see the Dockerfile): the same way to close the
// session's window on every host platform, with no window-manager or
// accessibility access on the host. At stop the host writes STOP_MARKER into a
// directory mounted read-only here, then waits a moment before removing the
// container. Closing is all this does: the container can close its own window
// at any time anyway.
const fs = require('fs');
const vscode = require('vscode');

const STOP_MARKER = '/run/cactus/control/stopping';

exports.activate = (context) => {
  const timer = setInterval(() => {
    if (fs.existsSync(STOP_MARKER)) {
      clearInterval(timer);
      vscode.commands.executeCommand('workbench.action.closeWindow');
    }
  }, 500);
  context.subscriptions.push({ dispose: () => clearInterval(timer) });
};

exports.deactivate = () => {};
