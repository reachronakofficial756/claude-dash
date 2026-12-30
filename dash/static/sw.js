// Shows notifications sent by the dashboard and opens the session when one is tapped.
self.addEventListener('push', event => {
  const note = event.data ? event.data.json() : { title: 'Claude Dash', body: '' };
  event.waitUntil(self.registration.showNotification(note.title, {
    body: note.body, tag: note.id || 'dash', renotify: true, data: { machine: note.machine, id: note.id }
  }));
});
self.addEventListener('notificationclick', event => {
  event.notification.close();
  const { machine, id } = event.notification.data || {};
  event.waitUntil(clients.matchAll({ type: 'window', includeUncontrolled: true }).then(open => {
    if (open.length) { open[0].postMessage({ machine, id }); return open[0].focus(); }
    return clients.openWindow(id ? '/?' + new URLSearchParams({ m: machine, s: id }) : '/');
  }));
});
