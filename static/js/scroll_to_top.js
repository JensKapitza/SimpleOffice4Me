(() => {
  "use strict";

  const button = document.createElement("button");
  const isEnglish = document.documentElement.lang.toLowerCase().startsWith("en");
  button.type = "button";
  button.className = "btn btn-primary rounded-pill shadow px-3";
  button.style.cssText = "position:fixed;right:1rem;bottom:1rem;z-index:1030;min-height:3rem;display:none;align-items:center;justify-content:center";
  button.textContent = isEnglish ? "Scroll to top" : "Nach oben scrollen";

  let framePending = false;
  const updateVisibility = () => {
    button.style.display = window.scrollY > 500 ? "inline-flex" : "none";
    framePending = false;
  };

  window.addEventListener("scroll", () => {
    if (framePending) return;
    framePending = true;
    window.requestAnimationFrame(updateVisibility);
  }, {passive: true});

  button.addEventListener("click", () => {
    const reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    window.scrollTo({top: 0, behavior: reduceMotion ? "auto" : "smooth"});
  });

  document.body.append(button);
  updateVisibility();
})();
