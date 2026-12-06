/**
 * Bridge Game Real-time UI Controller
 * Handles SSE events and DOM updates for the interactive game interface.
 */

/**
 * Listen for this player's own updates (bidding box, hand updates).
 *
 * Takes the page's shared EventSource rather than opening one: browsers allow only six
 * connections per origin, so every stream rides window.bridgeEventSource, created in
 * base.html.  See docs/README.sse.md.
 *
 * @param {EventSource} playerEventSource - the page's shared connection
 * @param {number} playerId - Player ID for redirects
 */
export function initPlayerEventStream(playerEventSource, playerId) {
    // Event names come from SSEEventTypes in app/sse_events.py; they must agree.
    playerEventSource.addEventListener('player-hand', function (e) {
        const data = JSON.parse(e.data);

        // Handle all fields that might be present in the event
        if ("bidding_box_html" in data) {
            updateBiddingBox(data.bidding_box_html, playerId);
        }

        if ("current_hand_html" in data) {
            updateCurrentHand(data);
        }

    });

    // stream-reset means "you missed events and I can't tell you which".  It cannot
    // currently fire: it needs EVENTSTREAM_STORAGE_CLASS, which is unset, so the server
    // stores nothing to notice a gap in.  Recovery lives in base.html instead, which
    // reloads on reconnect.  See docs/README.sse.md.
    playerEventSource.addEventListener('stream-reset', function (e) {
        console.log("playerEventSource got stream-reset: " + Object.keys(JSON.parse(e.data)));
    });

    return playerEventSource;
}

/**
 * Listen for table-wide updates (auction, tricks, game state).
 *
 * Takes the page's shared EventSource; see initPlayerEventStream.
 *
 * @param {EventSource} handEventSource - the page's shared connection
 */
export function initTableEventStream(handEventSource) {
    applyViewerRotation();

    // stream-reset means "you missed events and I can't tell you which".  It cannot
    // currently fire: it needs EVENTSTREAM_STORAGE_CLASS, which is unset, so the server
    // stores nothing to notice a gap in.  Recovery lives in base.html instead, which
    // reloads on reconnect.  See docs/README.sse.md.
    handEventSource.addEventListener('stream-reset', function (e) {
        console.log("handEventSource got stream-reset: " + Object.keys(JSON.parse(e.data)));
    });

    // Event names come from SSEEventTypes in app/sse_events.py; they must agree.
    handEventSource.addEventListener('table', function (e) {
        const data = JSON.parse(e.data);

        // Handle all fields that might be present in a single SSE message.
        if ("trick_counts_string" in data) {
            updateTrickCounts(data.trick_counts_string);
        }

        if ("trick_html" in data) {
            updateTrickDisplay(data.trick_html);
        }

        if ("auction_history_html" in data) {
            updateAuctionHistory(data.auction_history_html);
        }

        if ("contract_text" in data || "final_score" in data
            || "play_completion_deadline" in data || "abandoned" in data
            || "reseated" in data) {
            // Phase transition, game over, or the seats changed - reload to show new state
            window.location.reload();
        }
    });

    return handEventSource;
}

/**
 * Update bidding box when it's the player's turn
 * @param {string} html - Rendered bidding box HTML
 * @param {number} playerId - Player ID for redirect on missing container
 */
function updateBiddingBox(html, playerId) {
    const container = document.getElementById("toast-and-bidding-box");

    if (container === null) {
        // Hand ended; redirect to player home
        // TODO: redirect to current hand instead
        window.location = `/player/${playerId}/`;
        return;
    }

    container.innerHTML = html;
    // Re-initialize HTMX event handlers on new buttons
    htmx.process(container);
}

/**
 * Update player's current hand (cards available to play)
 * @param {Object} data - Event data containing current_hand_html and current_hand_direction
 */
// When we last repainted each direction, by the server's clock.
//
// current_hand_html is a whole snapshot of one direction's cards, so applying an old
// event overwrites a newer picture with an older one -- briefly showing a player cards
// they have already played.  It self-corrects on the next event, which is why this
// looks like a flicker rather than a stuck display.
//
// Events can arrive out of order because two processes publish them: django when a
// human acts, the bot when it does, and Redis pub/sub promises nothing about ordering
// between publishers.  send_timestamped_event stamps every one (see hand.py), which is
// what makes them sortable.
const lastPaintedAt = {};

function updateCurrentHand(data) {
    const { current_hand_html, current_hand_direction, time } = data;
    const container = document.getElementById(current_hand_direction);

    if (container === null) {
        return;
    }

    if (time !== undefined) {
        if (lastPaintedAt[current_hand_direction] > time) {
            console.log(`Ignoring a stale ${current_hand_direction} hand from ${time}`);
            return;
        }
        lastPaintedAt[current_hand_direction] = time;
    }

    container.outerHTML = current_hand_html;

    const newContainer = document.getElementById(current_hand_direction);
    if (newContainer === null) {
        throw new Error(`After swapping ${current_hand_direction}, element disappeared`);
    }

    htmx.process(newContainer);
}

/**
 * Update trick count display (e.g., "NS: 3, EW: 2")
 * @param {string} trickCountsText - Formatted trick counts
 */
function updateTrickCounts(trickCountsText) {
    const container = document.getElementById("trick-counts-string");
    if (container) {
        container.textContent = trickCountsText;
    }
}

/**
 * Update the current-trick display
 * @param {string} html - Rendered trick HTML
 */
function updateTrickDisplay(html) {
    const container = document.getElementById("_3x3-container");
    if (container) {
        container.innerHTML = html;
        applyViewerRotation();
    }
}

/**
 * Redraw the current-trick grid first-person: the viewer's seat at the bottom.
 *
 * The server always renders the grid with North on top (one payload serves every
 * viewer at the table), so the browser permutes the four seat cells afterwards.
 */
const SEAT_CLOCKWISE = ["N", "E", "S", "W"];
const DISPLAY_OFFSET = { S: 0, W: 1, N: 2, E: 3 };
const DISPLAY_BY_OFFSET = ["S", "W", "N", "E"];
const ARROW_BY_DISPLAY = { N: "↑", E: "→", S: "↓", W: "←" };

function seatAtDisplay(viewer, display) {
    return SEAT_CLOCKWISE[(SEAT_CLOCKWISE.indexOf(viewer) + DISPLAY_OFFSET[display]) % 4];
}

function applyViewerRotation() {
    const table = document.querySelector(".bridge-table[data-viewer-seat]");
    const viewer = table && table.dataset.viewerSeat;
    if (!viewer) {
        return;
    }

    const grid = document.querySelector("#_3x3-container .three-by-three-trick-display");
    if (!grid) {
        return;
    }

    const cells = Array.from(grid.children);
    if (cells.length !== 9) {
        return;
    }

    const bySeat = {};
    for (const cell of cells) {
        const card = cell.querySelector("[data-seat]");
        if (card) {
            bySeat[card.dataset.seat] = cell;
        }
    }

    const ordered = cells.slice();
    ordered[1] = bySeat[seatAtDisplay(viewer, "N")] || cells[1];
    ordered[3] = bySeat[seatAtDisplay(viewer, "W")] || cells[3];
    ordered[5] = bySeat[seatAtDisplay(viewer, "E")] || cells[5];
    ordered[7] = bySeat[seatAtDisplay(viewer, "S")] || cells[7];
    grid.replaceChildren(...ordered);

    const arrow = grid.querySelector(".trick-arrow[data-lead]");
    if (arrow) {
        const offset = (SEAT_CLOCKWISE.indexOf(arrow.dataset.lead) - SEAT_CLOCKWISE.indexOf(viewer) + 4) % 4;
        arrow.textContent = ARROW_BY_DISPLAY[DISPLAY_BY_OFFSET[offset]] || "";
    }
}

/**
 * Update auction history table
 * @param {string} html - Rendered auction HTML
 */
function updateAuctionHistory(html) {
    const container = document.getElementById("auction");
    if (container) {
        // The fragment carries the same id as the element it replaces, so swap the
        // element rather than nesting one inside the other.
        container.outerHTML = html;
    }
}

/**
 * Select-then-confirm: first click selects a card/bid, second click confirms it.
 * Clicking a different button switches the selection. Clicking outside deselects.
 */
export function initConfirmClick() {
    document.addEventListener("click", function (e) {
        const btn = e.target.closest(".confirm-click");

        if (!btn) {
            // Clicked outside any confirm-click button — deselect all
            document.querySelectorAll(".confirm-click.selected").forEach(el => {
                el.classList.remove("selected");
            });
            return;
        }

        if (btn.classList.contains("selected")) {
            // Second click on selected button — confirm the action
            btn.classList.remove("selected");
            if (btn.classList.contains("pcard")) {
                flyCardToTrick(btn);
            }
            btn.dispatchEvent(new CustomEvent("confirmed"));
        } else {
            // First click — select this button, deselect any others
            document.querySelectorAll(".confirm-click.selected").forEach(el => {
                el.classList.remove("selected");
            });
            btn.classList.add("selected");
        }
    });
}

/**
 * Animate a played card from the hand into the current-trick slot.
 *
 * The server repaints the table over SSE a moment later; this is just the visual
 * "the card left my hand and landed on the table" bit in between.  A fixed-position
 * clone does the flying, so the real element (and htmx's bookkeeping) is untouched.
 *
 * The slot is found by its `data-seat`, not by a fixed compass index: the grid gets
 * permuted into the viewer's first-person layout by `applyViewerRotation`, so for
 * anybody but a South viewer the seat is not in its conventional cell any more and a
 * hard-coded index would fly the card to somebody else's spot.
 */
const SEAT_LETTER_BY_HAND_ID = { North: "N", East: "E", South: "S", West: "W" };

function flyCardToTrick(card) {
    const hand = card.closest(".hand");
    // Own hand: id="North"; a hand we are only watching: id="table-North".
    const seatName = hand ? hand.id.replace(/^table-/, "") : null;
    const seatLetter = SEAT_LETTER_BY_HAND_ID[seatName];

    function currentSlot() {
        if (seatLetter) {
            const slotCard = document.querySelector(
                '#_3x3-container [data-seat="' + seatLetter + '"]'
            );
            if (slotCard) {
                return slotCard.closest(".trick-cell");
            }
        }
        return document.getElementById("_3x3-container");
    }

    const target = currentSlot();
    if (!target) {
        return;
    }

    const from = card.getBoundingClientRect();
    // Measure the card-sized thing in the slot, not the whole 3x3 cell, so the
    // ghost lands at exactly the size the SSE-painted card will have.
    const slotCard = target.querySelector(".trick-card");
    const to = (slotCard || target).getBoundingClientRect();
    if (!from.width || !to.width) {
        return;
    }

    // The flight is transform-only, and the ghost has the same face as the real
    // card, so it can be handed over to the SSE-painted card without a flash.
    const ghost = card.cloneNode(true);
    ghost.classList.add("pcard--flying");
    ghost.classList.remove("selected", "is-selected");
    ghost.style.left = from.left + "px";
    ghost.style.top = from.top + "px";
    ghost.style.width = from.width + "px";
    ghost.style.height = from.height + "px";
    document.body.appendChild(ghost);

    const dx = to.left + to.width / 2 - (from.left + from.width / 2);
    const dy = to.top + to.height / 2 - (from.top + from.height / 2);
    const scale = Math.min(1, to.width / from.width);

    card.style.visibility = "hidden";

    requestAnimationFrame(function () {
        requestAnimationFrame(function () {
            ghost.style.transform =
                "translate(" + dx + "px, " + dy + "px) scale(" + scale.toFixed(3) + ")";
        });
    });

    // Keep the ghost until the real card shows up in that slot, then drop it in the
    // same frame.  Removing it on a fixed timer used to leave a visible gap when the
    // SSE update arrived late (or a double image when it arrived early).
    const startedAt = performance.now();
    const timer = window.setInterval(function () {
        const slot = currentSlot();
        const landed = slot && slot.querySelector(".pcard[data-card]");
        const age = performance.now() - startedAt;

        if ((landed && age > 300) || age > 1600) {
            window.clearInterval(timer);
            ghost.remove();
            card.style.visibility = "";
        }
    }, 50);
}
/**
 * Initialize error toast for HTMX response errors
 */
export function initErrorToast() {
    htmx.on("htmx:responseError", function(evt) {
        const errorToast = document.getElementById('errorToast');
        if (!errorToast) return;
        const toastBootstrap = bootstrap.Toast.getOrCreateInstance(errorToast);
        const errorText = document.getElementById('errorText');

        errorText.innerHTML = evt.detail.xhr.responseText;
        toastBootstrap.show();
    });
}
/**
 * 一次只提交一个叫牌/出牌。
 *
 * 症状（真人报的）：一开始叫牌时连点同一个按钮，看着没反应；过一会儿叫牌盘显示
 * 已经过了好几轮，每一轮都是那同一个叫品。原因是每一次点击都变成了一个 POST，
 * 而叫牌很快转回同一个人（对面是电脑时尤其快），于是排队的那几次都被当成"这一轮
 * 的选择"接受了。
 *
 * 做法：第一个请求发出后把其余按钮锁住一小会儿，页面被换掉（SSE 推新叫牌盘 /
 * 重新加载）再解锁。hx-sync="this:drop" 只挡住同一个按钮的重叠请求，挡不住
 * "点一下、等 50ms、再点一下"，所以还要这把锁。
 */
const SUBMIT_LOCK_MS = 1500;
let submitLockedUntil = 0;

document.addEventListener("htmx:beforeRequest", function (event) {
    const elt = event.detail.elt;
    if (!elt || !elt.matches || !elt.matches("[data-once]")) return;

    const now = Date.now();
    if (now < submitLockedUntil) {
        event.preventDefault();
        return;
    }
    submitLockedUntil = now + SUBMIT_LOCK_MS;
    document.querySelectorAll("[data-once]").forEach(function (button) {
        button.classList.add("is-sending");
        button.setAttribute("aria-busy", "true");
    });
});

// 出错时立刻放开，别让人以为界面死了。
document.addEventListener("htmx:responseError", function () {
    submitLockedUntil = 0;
    document.querySelectorAll("[data-once].is-sending").forEach(function (button) {
        button.classList.remove("is-sending");
        button.removeAttribute("aria-busy");
    });
});
