import React from 'react';
import ReactDOM from 'react-dom/client';
import { App } from './App';
import { UpdateWindow } from './components/UpdateWindow';
import { HudBarApp } from './components/HudBarApp';
import { ErrorBoundary } from './components/ErrorBoundary';
import './styles/app.css';

const isUpdateView = typeof window !== 'undefined' &&
  new URLSearchParams(window.location.search).get('view') === 'update';

const isHudView =
  typeof window !== 'undefined' &&
  new URLSearchParams(window.location.search).get('view') === 'hud';

if (isHudView && typeof document !== 'undefined') {
  document.documentElement.classList.add('is-hud-window');
  document.body.classList.add('is-hud-window');
}

ReactDOM.createRoot(document.getElementById('root') as HTMLElement).render(
  <React.StrictMode>
    <ErrorBoundary>{isUpdateView ? <UpdateWindow /> : isHudView ? <HudBarApp /> : <App />}</ErrorBoundary>
  </React.StrictMode>,
);
