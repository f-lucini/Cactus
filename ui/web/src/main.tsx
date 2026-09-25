import React from 'react';
import ReactDOM from 'react-dom/client';
import { App } from './App';
import { signInFromAddress } from './auth';

// A login code in the address is traded before the first API call.
signInFromAddress().finally(() => {
  ReactDOM.createRoot(document.getElementById('root')!).render(
    <React.StrictMode>
      <App />
    </React.StrictMode>
  );
});
