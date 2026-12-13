"use client";

import { useEffect } from "react";

// Only presence is shared between mounted editors. Point content never leaves React state.
const dirtyEditors = new Set<symbol>();
let removeGuards: (() => void) | undefined;
const warning = "Leave this page? Unsaved model point edits will be discarded.";

type ModelNavigation = Event & {
  destination: { url: string; sameDocument: boolean };
  hashChange: boolean;
};

function guardNavigation() {
  let confirmedUnload = false;
  let reset: ReturnType<typeof setTimeout> | undefined;
  function beforeUnload(event: BeforeUnloadEvent) {
    if (confirmedUnload) { confirmedUnload = false; return; }
    event.preventDefault();
    event.returnValue = "";
  }
  function click(event: MouseEvent) {
    if (event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    const link = event.target instanceof Element ? event.target.closest("a[href]") : null;
    if (!(link instanceof HTMLAnchorElement) || link.hasAttribute("download") || (link.target && link.target !== "_self")) return;
    const target = new URL(link.href);
    if (target.protocol !== "http:" && target.protocol !== "https:") return;
    if (target.origin === location.origin && target.pathname === location.pathname && target.search === location.search && target.hash) return;
    event.preventDefault();
    event.stopImmediatePropagation();
    if (!window.confirm(warning)) return;
    // A confirmed link leaves through the browser, before a client router can unmount
    // the editor. Consume the one unload confirmation; a failed navigation stays guarded.
    confirmedUnload = true;
    reset = setTimeout(() => { confirmedUnload = false; }, 0);
    window.location.assign(link.href);
  }
  function navigate(event: Event) {
    const navigation = event as ModelNavigation;
    if (!event.cancelable || !navigation.destination.sameDocument || navigation.hashChange || navigation.destination.url === location.href) return;
    if (!window.confirm(warning)) event.preventDefault();
  }
  const navigation = (window as Window & { navigation?: EventTarget }).navigation;
  window.addEventListener("beforeunload", beforeUnload);
  document.addEventListener("click", click, true);
  // Covers same-document Back/Forward and router transitions in supporting browsers.
  // Do not patch history or add entries: unsupported browsers still guard links/unload.
  navigation?.addEventListener("navigate", navigate);
  return () => {
    clearTimeout(reset);
    window.removeEventListener("beforeunload", beforeUnload);
    document.removeEventListener("click", click, true);
    navigation?.removeEventListener("navigate", navigate);
  };
}

export function useUnsavedPoints(dirty: boolean) {
  useEffect(() => {
    if (!dirty) return;
    const editor = Symbol();
    dirtyEditors.add(editor);
    if (dirtyEditors.size === 1) removeGuards = guardNavigation();
    return () => {
      dirtyEditors.delete(editor);
      if (!dirtyEditors.size) { removeGuards?.(); removeGuards = undefined; }
    };
  }, [dirty]);
}
