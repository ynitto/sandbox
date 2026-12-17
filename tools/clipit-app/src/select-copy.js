"use strict";

// Puts the card picked in the list on the clipboard: at once for a click, after a short pause for the
// arrow keys, so that moving past cards does not write each one (Windows keeps every write in its
// clipboard history). Leaving the panel copies a pending card at once; another action drops it.
(() => {
  function createSelectionCopy(copy, { delay = 350, setTimer = setTimeout, clearTimer = clearTimeout } = {}) {
    let timer = null;
    let pending = null;

    function cancel() {
      if (timer !== null) clearTimer(timer);
      timer = pending = null;
    }

    function now(id) {
      cancel();
      return copy(id);
    }

    return {
      now,
      cancel,
      later(id) {
        cancel();
        pending = id;
        timer = setTimer(() => now(id), delay);
      },
      flush: () => pending === null ? undefined : now(pending),
    };
  }

  if (typeof module === "undefined") Object.assign(globalThis, { createSelectionCopy });
  else module.exports = { createSelectionCopy };
})();
