// Toutes les 3 s, on regarde si le site répond encore. S'il est tombé, on recharge :
// la page d'erreur s'affiche, et elle revient d'elle-même quand le site est réparé.
(function suivre() {
  setTimeout(async () => {
    try {
      const r = await fetch("/", { cache: "no-store" });
      if (r.status === 503) return location.reload();
    } catch (e) { /* coupure du téléphone : on garde la page */ }
    suivre();
  }, 3000);
})();
