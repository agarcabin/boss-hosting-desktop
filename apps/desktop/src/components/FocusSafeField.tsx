import React, { useEffect } from 'react';
import { ipc } from '../lib/ipc';

/**
 * Focus-safe <input> wrapper:
 * Temporarily removes `WS_EX_NOACTIVATE` only while the input is focused so normal
 * sidebar button clicks never steal focus from BOSS or interrupt Chinese IME input.
 */
export function FocusSafeInput(
  props: React.InputHTMLAttributes<HTMLInputElement>,
): React.JSX.Element {
  const { onFocus, onBlur, ...rest } = props;

  useEffect(() => {
    return () => {
      void ipc.setInputFocusMode(false);
    };
  }, []);

  return (
    <input
      {...rest}
      onFocus={(e) => {
        void ipc.setInputFocusMode(true);
        onFocus?.(e);
      }}
      onBlur={(e) => {
        void ipc.setInputFocusMode(false);
        onBlur?.(e);
      }}
    />
  );
}

/**
 * Focus-safe <textarea> wrapper matching FocusSafeInput semantics.
 */
export function FocusSafeTextarea(
  props: React.TextareaHTMLAttributes<HTMLTextAreaElement>,
): React.JSX.Element {
  const { onFocus, onBlur, ...rest } = props;

  useEffect(() => {
    return () => {
      void ipc.setInputFocusMode(false);
    };
  }, []);

  return (
    <textarea
      {...rest}
      onFocus={(e) => {
        void ipc.setInputFocusMode(true);
        onFocus?.(e);
      }}
      onBlur={(e) => {
        void ipc.setInputFocusMode(false);
        onBlur?.(e);
      }}
    />
  );
}
