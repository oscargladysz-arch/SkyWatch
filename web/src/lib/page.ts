/** Loads the page again. A chunk that failed to load and a lost WebGL context need more than a new render. */
export function reloadPage(): void {
  window.location.reload()
}
