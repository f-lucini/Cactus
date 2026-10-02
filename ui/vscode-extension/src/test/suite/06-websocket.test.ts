/**
 * A server restart, as after an update (`cactus-ui --stop`, `cactus-ui`):
 * the token changes, the WebSocket drops, and the extension comes back on
 * its own, with the new token, without a reload. Last: the other suites need
 * the server they started with.
 */

import * as assert from 'assert';
import { readApiToken, startServer, stopServer } from '../host';
import { activated, labelOf, waitFor } from './helpers';

describe('Server restart', function () {
  this.timeout(5 * 60_000);

  it('reconnects the WebSocket and the views with the new token', async function () {
    const api = await activated();
    await waitFor('the WebSocket to be connected', () => api.ws.isConnected, 60_000);
    const before = await readApiToken();

    await stopServer();
    await waitFor('the WebSocket to notice the server is gone', () => !api.ws.isConnected, 60_000);
    await startServer();
    assert.notStrictEqual(await readApiToken(), before, 'a server start rotates the token');

    // The backoff grows to some seconds while the server is down: well within this.
    await waitFor('the WebSocket to reconnect', () => api.ws.isConnected, 120_000, 1000);
    const items = await api.sessionProvider.getChildren();
    assert.notStrictEqual(labelOf(items[0]), 'Error loading sessions', String(items[0]?.description));
  });
});
