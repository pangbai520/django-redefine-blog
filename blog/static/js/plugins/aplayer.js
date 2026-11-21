(function () {
  const container = document.getElementById("aplayer");
  const tracksElement = document.getElementById("aplayer-tracks");
  const settingsElement = document.getElementById("aplayer-settings");

  if (!container || !tracksElement || !window.APlayer) return;

  const parseJson = (element, fallback) => {
    try {
      return JSON.parse(element.textContent || "");
    } catch (error) {
      return fallback;
    }
  };

  const tracks = parseJson(tracksElement, []);
  const parsedSettings = parseJson(settingsElement, {});
  const settings = parsedSettings && typeof parsedSettings === "object"
    && !Array.isArray(parsedSettings) ? parsedSettings : {};
  if (!Array.isArray(tracks) || tracks.length === 0) return;

  function mediaUrl(value) {
    if (typeof value !== "string" || !value.trim()) return "";
    try {
      const url = new URL(value, document.baseURI);
      if (url.protocol === "https:" || (url.protocol === "http:" && url.origin === location.origin)) {
        return url.href.replaceAll("'", "%27").replaceAll("(", "%28").replaceAll(")", "%29");
      }
    } catch {
      return "";
    }
    return "";
  }

  function themeColor(value) {
    return /^#(?:[0-9a-f]{3}|[0-9a-f]{6})$/i.test(value || "") ? value : "";
  }

  const audio = tracks
    .filter((track) => track && track.url)
    .map((track) => ({
      name: track.name || "Untitled",
      artist: track.artist || "",
      url: mediaUrl(track.url),
      cover: mediaUrl(track.cover),
      lrc: mediaUrl(track.lrc),
      theme: themeColor(track.theme),
    }))
    .filter((track) => track.url);
  if (audio.length === 0) return;

  const type = settings.type === "mini" ? "mini" : "fixed";
  const options = {
    ...settings,
    theme: themeColor(settings.theme) || "#b7daff",
    container,
    audio,
    mini: type === "mini",
    fixed: type === "fixed",
    lrcType: type === "fixed" ? 3 : 0,
  };

  const player = new window.APlayer(options);
  window.aplayer = player;
  container.classList.toggle("aplayer-floating-mini", type === "mini");

  if (type === "fixed") {
    // restore the info panel in fixed mode, because this bundled APlayer hides it by default
    player.setMode("normal");
    player.template.info.style.display = "block";
    const lrcButton = container.querySelector(".aplayer-icon-lrc");
    if (lrcButton) lrcButton.click();
  }
})();
