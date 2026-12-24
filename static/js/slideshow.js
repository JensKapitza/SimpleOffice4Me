(function () {
  "use strict";

  // This changes only the frame around the original image, never its bytes.
  const frameOptions = [
    ["auto", "Auto", "Auto"], ["original", "Originalformat", "Original aspect ratio"],
    ["wide", "16:9", "16:9"], ["classic", "4:3", "4:3"], ["portrait", "Hochformat 9:16", "Portrait 9:16"],
  ];
  function frameMode(value) {
    return frameOptions.some(([mode]) => mode === value) ? value : "auto";
  }

  function addFrameControl(carousel, anchor) {
    if (!anchor || !window.CSS?.supports("(width: 1cqw) and (container-type: size)")) return;
    const english = document.documentElement.lang === "en";
    const field = document.createElement("label");
    field.className = "small d-flex flex-wrap align-items-center gap-2 mt-2";
    const caption = document.createElement("span");
    caption.id = "slide-frame-label";
    caption.textContent = english ? "Image frame" : "Bildformat";
    field.append(caption);
    const select = document.createElement("select");
    select.className = "form-select form-select-sm w-auto";
    select.id = "slide-frame-mode";
    select.dataset.noHelp = "true";
    select.setAttribute("aria-labelledby", caption.id);
    for (const [mode, de, en] of frameOptions) {
      const option = document.createElement("option");
      option.value = mode;
      option.textContent = english ? en : de;
      select.append(option);
    }
    const change = () => { carousel.dataset.slideFrame = frameMode(select.value); };
    select.addEventListener("change", change);
    field.append(select);
    anchor.after(field);
    change();
  }

  function filmstripKeyIndex(event, thumbnails) {
    if (event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return -1;
    const index = thumbnails.indexOf(event.target);
    if (index < 0 || thumbnails.length < 2) return -1;
    if (event.key === "Home") return 0;
    if (event.key === "End") return thumbnails.length - 1;
    if (event.key === "ArrowLeft") return (index + thumbnails.length - 1) % thumbnails.length;
    if (event.key === "ArrowRight") return (index + 1) % thumbnails.length;
    return -1;
  }

  function initializeSlideshow() {
    const modalElement = document.getElementById("slideshow");
    const carouselElement = document.getElementById("image-carousel");
    const seconds = document.getElementById("slide-seconds");
    const secondsValue = document.getElementById("slide-seconds-value");
    const autostart = document.getElementById("slide-autostart");
    const start = document.getElementById("slide-autoplay-start");
    const stop = document.getElementById("slide-autoplay-stop");
    const counter = document.getElementById("slide-counter");
    const originalLink = document.getElementById("slide-open-original");
    const currentTitle = document.getElementById("slide-current-title");
    const currentMeta = document.getElementById("slide-current-meta");
    const currentTags = document.getElementById("slide-current-tags");
    const filmstrip = document.getElementById("slide-filmstrip");
    if (!modalElement || !carouselElement || !seconds || !secondsValue || !autostart ||
        !start || !stop || !counter || !originalLink || !currentTitle || !currentMeta ||
        !currentTags || !filmstrip || !window.bootstrap?.Carousel) return;

    addFrameControl(carouselElement, seconds.closest("label"));
    const items = Array.from(carouselElement.querySelectorAll(".carousel-item"));
    const originals = items.map(item => item.dataset.originalUrl);
    const thumbnails = Array.from(filmstrip.querySelectorAll(".slideshow-thumb"));
    const carousel = window.bootstrap.Carousel.getOrCreateInstance(carouselElement, {
      interval: false,
      ride: false,
      pause: false,
      wrap: true
    });
    let timer = null;
    let playing = false;
    const delay = () => Math.min(60, Math.max(3, Number(seconds.value) || 5)) * 1000;
    const updateDelayLabel = () => { secondsValue.textContent = String(Math.round(delay() / 1000)); };

    function setFilmstripTabStop(index) {
      thumbnails.forEach((thumbnail, i) => { thumbnail.tabIndex = i === index ? 0 : -1; });
    }

    function showSlideState(index) {
      const safeIndex = Math.min(items.length - 1, Math.max(0, index));
      const item = items[safeIndex];
      counter.textContent = `${safeIndex + 1} / ${originals.length}`;
      originalLink.href = originals[safeIndex];
      currentTitle.textContent = item?.dataset.slideTitle || "";
      currentMeta.textContent = item?.dataset.slideMeta || "";
      currentTags.textContent = item?.dataset.slideTags || "";
      setFilmstripTabStop(safeIndex);
      thumbnails.forEach((thumbnail, thumbnailIndex) => {
        const active = thumbnailIndex === safeIndex;
        thumbnail.classList.toggle("active", active);
        thumbnail.setAttribute("aria-current", String(active));
      });
      thumbnails[safeIndex]?.scrollIntoView({behavior: "smooth", block: "nearest", inline: "center"});
    }

    function stopAutoplay({restoreFocus = true} = {}) {
      const transferFocus = restoreFocus && document.activeElement === stop;
      playing = false;
      if (timer !== null) window.clearTimeout(timer);
      timer = null;
      start.disabled = originals.length < 2;
      stop.disabled = true;
      if (transferFocus && !start.disabled) start.focus({preventScroll: true});
    }

    function schedule() {
      if (timer !== null) window.clearTimeout(timer);
      timer = null;
      if (playing && originals.length > 1) {
        timer = window.setTimeout(() => carousel.next(), delay());
      }
    }

    function startAutoplay() {
      if (originals.length < 2) return;
      const transferFocus = document.activeElement === start;
      playing = true;
      start.disabled = true;
      stop.disabled = false;
      if (transferFocus) stop.focus({preventScroll: true});
      schedule();
    }

    start.addEventListener("click", startAutoplay);
    stop.addEventListener("click", stopAutoplay);
    seconds.addEventListener("input", () => { updateDelayLabel(); if (playing) schedule(); });
    autostart.addEventListener("change", () => {
      if (autostart.checked) startAutoplay();
      else stopAutoplay();
    });
    modalElement.addEventListener("shown.bs.modal", () => {
      const activeIndex = Math.max(0, items.findIndex(item => item.classList.contains("active")));
      showSlideState(activeIndex);
      if (autostart.checked) startAutoplay();
    });
    modalElement.addEventListener("hidden.bs.modal", () => stopAutoplay({restoreFocus: false}));
    carouselElement.querySelectorAll("[data-bs-slide], [data-bs-slide-to]").forEach(control => {
      control.addEventListener("click", () => { if (playing) schedule(); });
    });
    carouselElement.addEventListener("slid.bs.carousel", event => {
      const index = Number.isInteger(event.to) ? event.to : 0;
      showSlideState(index);
      schedule();
    });
    filmstrip.addEventListener("keydown", event => {
      const index = filmstripKeyIndex(event, thumbnails);
      if (index < 0) return;
      event.preventDefault();
      event.stopPropagation();
      stopAutoplay();
      setFilmstripTabStop(index);
      thumbnails[index].focus({preventScroll: true});
      carousel.to(index);
    });
    modalElement.addEventListener("keydown", event => {
      if (event.key === " " && !["INPUT", "SELECT", "OPTION", "TEXTAREA", "BUTTON", "A", "SUMMARY"].includes(event.target.tagName)) {
        event.preventDefault();
        if (playing) stopAutoplay(); else startAutoplay();
      }
    });
    updateDelayLabel();
    showSlideState(0);
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", initializeSlideshow, {once: true});
  } else {
    initializeSlideshow();
  }
}());
