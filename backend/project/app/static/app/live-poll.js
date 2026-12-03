/*
 * Reload a page when the server says its state changed.
 *
 * Some pages show things other people do -- who is in a room, who signed up, whether
 * a director paused play -- but have nothing to listen for on the SSE connection
 * (see docs/README.sse.md: one connection per page, and only pages that need one take
 * a share of the browser's six). For those, poll a tiny JSON endpoint instead:
 *
 *   <div data-live-poll-url="/room/ABC123/state/" data-live-poll-token="..."></div>
 *   <script src="{% static 'app/live-poll.js' %}"></script>
 *
 * The endpoint returns {"state": "<token>", "redirect": null | "<url>"}. We reload when
 * the token differs from the one rendered into the page, and navigate when the server
 * says this viewer belongs somewhere else (e.g. play started and they have a hand).
 */
(function () {
    "use strict";

    function start(root) {
        var url = root.dataset.livePollUrl;
        if (!url) return;

        var token = root.dataset.livePollToken || "";
        var intervalMs = parseInt(root.dataset.livePollInterval || "2500", 10);
        var stopped = false;

        function poll() {
            if (stopped || document.hidden) return;

            fetch(url, {
                headers: { "Accept": "application/json" },
                cache: "no-store",
                credentials: "same-origin"
            })
                .then(function (response) {
                    return response.ok ? response.json() : null;
                })
                .then(function (data) {
                    if (!data || stopped) return;

                    if (data.redirect) {
                        stopped = true;
                        window.location.href = data.redirect;
                    } else if (data.state && data.state !== token) {
                        stopped = true;
                        window.location.reload();
                    }
                })
                .catch(function () {
                    // Offline or the server is restarting; the next tick tries again.
                });
        }

        window.setInterval(poll, intervalMs);
    }

    function init() {
        document.querySelectorAll("[data-live-poll-url]").forEach(start);
    }

    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", init);
    } else {
        init();
    }
})();
