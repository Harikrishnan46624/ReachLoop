import "@testing-library/jest-dom/vitest";

// jsdom has <dialog> but not its methods. Enough of them for the app's dialogs: open shows the
// content, close fires the "close" event React listens for.
if (typeof HTMLDialogElement !== "undefined" && !HTMLDialogElement.prototype.showModal) {
  HTMLDialogElement.prototype.showModal = function showModal(this: HTMLDialogElement) {
    this.setAttribute("open", "");
  };
  HTMLDialogElement.prototype.show = function show(this: HTMLDialogElement) {
    this.setAttribute("open", "");
  };
  HTMLDialogElement.prototype.close = function close(this: HTMLDialogElement) {
    if (!this.hasAttribute("open")) return;
    this.removeAttribute("open");
    this.dispatchEvent(new Event("close"));
  };
}

// Scroll restoration calls window.scrollTo, which jsdom does not implement.
window.scrollTo = () => {};
