/* Recover only this PyWebIO page, whether opened directly or inside the desktop iframe. */
(function (root, watchSession) {
    if (typeof module === 'object' && module.exports) {
        module.exports = watchSession;
    } else {
        watchSession(root);
    }
}(typeof window === 'undefined' ? null : window, function (win) {
    'use strict';
    const session = win.WebIO._state.CurrentSession;
    const socket = session.ws;
    let lastCheck = Date.now();
    let silent = false;
    let timer;
    let probing = false;
    let stopped = false;
    // Developers can still disable automatic recovery with `reload = 0` in the console.
    win.reload = 1;

    function disconnected() {
        return !stopped && win.reload === 1 && win.WebIO._state.CurrentSession === session
            && (session.closed() || silent);
    }

    function schedule(delay) {
        if (timer !== undefined || probing || !disconnected()) return;
        timer = win.setTimeout(probe, delay);
    }

    async function probe() {
        timer = undefined;
        if (!disconnected()) return;
        probing = true;
        const controller = new AbortController();
        const timeout = win.setTimeout(() => controller.abort(), 4000);
        let ready = false;
        try {
            // PyWebIO's HTTP test endpoint returns an empty response without opening a session.
            const response = await win.fetch('?test=1', {
                cache: 'no-store', redirect: 'error', signal: controller.signal,
            });
            ready = response.status === 200 && await response.text() === '';
        } catch (_) {
            // The backend or network may resume later than the renderer.
        } finally {
            win.clearTimeout(timeout);
            probing = false;
        }
        if (ready && disconnected()) {
            stopped = true;
            win.location.reload();
            return;
        }
        schedule(4000);
    }

    function endGrace() {
        if (!silent) return;
        silent = false;
        win.clearTimeout(timer);
        timer = undefined;
    }

    function onClose() {
        endGrace();
        schedule(4000);
    }

    function check() {
        const now = Date.now();
        if (session.closed()) {
            // The close callback can be missed while the renderer is suspended.
            onClose();
        } else if (now - lastCheck > 15000) {
            // A half-open socket may still look connected. Allow several two-second
            // PyWebIO polls to arrive before replacing the session after a wake.
            silent = true;
            schedule(8000);
        }
        lastCheck = now;
    }

    socket.addEventListener('message', endGrace);
    session.on_session_close(onClose);
    win.setInterval(check, 2000);
    win.addEventListener('focus', check);
    win.addEventListener('pageshow', check);
    win.addEventListener('pagehide', event => { if (!event.persisted) stopped = true; });
}));
