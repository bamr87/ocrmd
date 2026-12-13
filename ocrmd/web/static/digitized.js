/* Fit each line of a digitized page (ocrmd/digitize.py) to the width it occupied on the paper, the way
   a PDF text layer is fitted: the browser's font is not the book's, so each line is scaled horizontally
   to its measured box. Shared by the page view and the standalone / exported HTML, which inlines it.
   Three passes (reset, measure, apply) so the browser lays the page out once, not once per line. */
function fitDigitized(root) {
  const lines = Array.from((root || document).querySelectorAll(".dpage .dl"));
  const spans = lines.map((el) => el.firstElementChild);
  spans.forEach((sp) => { if (sp) sp.style.transform = ""; });
  const sizes = lines.map((el, i) => [spans[i] ? spans[i].getBoundingClientRect().width : 0, el.getBoundingClientRect().width]);
  sizes.forEach(([natural, target], i) => {
    if (spans[i] && natural > 0 && target > 0) spans[i].style.transform = `scaleX(${Math.min(3, Math.max(0.3, target / natural))})`;
  });
}
if (typeof window !== "undefined") {
  window.fitDigitized = fitDigitized;
  if (document.fonts && document.fonts.ready) document.fonts.ready.then(() => { if (document.body && document.body.classList.contains("dstandalone")) fitDigitized(document); });
}
