/**
 * Hook for browser/native notifications.
 */

import { useCallback, useEffect, useState } from 'react';

export interface NotificationOptions {
  title: string;
  body: string;
  icon?: string;
  tag?: string;
  requireInteraction?: boolean;
  onClick?: () => void;
}

export interface UseNotificationsReturn {
  permission: NotificationPermission | 'unsupported';
  requestPermission: () => Promise<boolean>;
  showNotification: (options: NotificationOptions) => void;
}

export function useNotifications(): UseNotificationsReturn {
  const [permission, setPermission] = useState<NotificationPermission | 'unsupported'>(
    typeof Notification !== 'undefined' ? Notification.permission : 'unsupported'
  );

  // Update permission state when it changes
  useEffect(() => {
    if (typeof Notification === 'undefined') {
      setPermission('unsupported');
      return;
    }

    setPermission(Notification.permission);
  }, []);

  const requestPermission = useCallback(async (): Promise<boolean> => {
    if (typeof Notification === 'undefined') {
      return false;
    }

    if (Notification.permission === 'granted') {
      return true;
    }

    if (Notification.permission === 'denied') {
      return false;
    }

    try {
      const result = await Notification.requestPermission();
      setPermission(result);
      return result === 'granted';
    } catch {
      return false;
    }
  }, []);

  const showNotification = useCallback(
    ({ title, body, icon, tag, requireInteraction, onClick }: NotificationOptions) => {
      if (typeof Notification === 'undefined' || Notification.permission !== 'granted') {
        return;
      }

      const notification = new Notification(title, {
        body,
        icon,
        tag,
        requireInteraction,
      });

      if (onClick) {
        notification.onclick = () => {
          onClick();
          notification.close();
        };
      }
    },
    []
  );

  return {
    permission,
    requestPermission,
    showNotification,
  };
}
