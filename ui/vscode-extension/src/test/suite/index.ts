/**
 * Runs inside the VS Code that runTest.ts launched (--extensionTestsPath):
 * mocha over the *.test.js files next to this one, in name order (the
 * numbers: the server restart comes last), with the spec report on the
 * console and, when CACTUS_EXT_ARTIFACTS names a directory, a JUnit XML
 * file there for the test machine to upload.
 */

import * as fs from 'fs';
import * as path from 'path';
// mocha 12 is an ES module, loaded here with require(): the extension host's
// Node must be 20.19 or 22.12 and later (VS Code 1.101 on, Electron 35).
import Mocha from 'mocha';
import { ui } from './helpers';

export const JUNIT_FILE = 'vscode-extension-junit.xml';

/** mocha takes one reporter: this one feeds both. */
class SpecAndJUnit {
  private junit?: Mocha.reporters.XUnit;

  constructor(runner: Mocha.Runner, options: Mocha.MochaOptions) {
    new Mocha.reporters.Spec(runner, options);
    const dir = process.env.CACTUS_EXT_ARTIFACTS;
    if (dir) {
      // mocha's xunit format is the JUnit one CI tools read.
      this.junit = new Mocha.reporters.XUnit(runner, {
        reporterOptions: { output: path.join(dir, JUNIT_FILE), suiteName: 'cactus VS Code extension' },
      });
    }
  }

  done(failures: number, fn: (failures: number) => void): void {
    if (this.junit) {
      this.junit.done(failures, fn);
    } else {
      fn(failures);
    }
  }
}

export function run(): Promise<void> {
  // Before any test: every message and pick is recorded and answered from here on.
  ui.install();
  const mocha = new Mocha({
    ui: 'bdd',
    color: true,
    timeout: 60_000,
    reporter: SpecAndJUnit as unknown as typeof Mocha.reporters.Base,
  });
  for (const file of fs.readdirSync(__dirname).filter((f) => f.endsWith('.test.js')).sort()) {
    mocha.addFile(path.join(__dirname, file));
  }
  return new Promise((resolve, reject) => {
    const runner = mocha.run((failures) => {
      // Read by runTest.ts: an editor other than VS Code (Cursor) may exit 0 whatever this returns.
      const result = process.env.CACTUS_EXT_RESULT;
      if (result) {
        fs.writeFileSync(result, JSON.stringify({ tests: runner.total, failures }));
      }
      return failures > 0 ? reject(new Error(`${failures} test(s) failed`)) : resolve();
    });
  });
}
