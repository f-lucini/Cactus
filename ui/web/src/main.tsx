import React from 'react';
import ReactDOM from 'react-dom/client';
import { App } from './App';
import { addressHasLoginCode, getToken, signInFromAddress } from './auth';

// A login code in the address is traded before the first API call.
signInFromAddress().finally(() => {
  ReactDOM.createRoot(document.getElementById('root')!).render(
    <React.StrictMode>
      <App />
    </React.StrictMode>
  );
});

// A login link opened in this tab when it is already loaded (pasted, or a page
// left signed out by a server restart) changes only the fragment: no new page
// load. The code is traded the same way; the page starts over only when that
// changed the token (signed in, or signed in to a restarted server).
window.addEventListener('hashchange', () => {
  if (addressHasLoginCode()) {
    const before = getToken();
    signInFromAddress().finally(() => {
      if (getToken() !== before) {
        window.location.reload();
      }
    });
  }
});
