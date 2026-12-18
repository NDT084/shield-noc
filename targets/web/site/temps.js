// Temps réel de chargement, mesuré par le navigateur : la panne « site lent » se voit ici.
addEventListener("load", () => {
  const s = performance.now() / 1000;
  document.getElementById("temps").textContent =
    "· chargé en " + s.toFixed(1).replace(".", ",") + " s";
});
