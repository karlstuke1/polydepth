(() => {
  const paymentLinkUrl = "https://buy.stripe.com/28E3cu4braRA2pd7Akg3600";

  document.querySelectorAll("[data-payment-link]").forEach((anchor) => {
    if (!(anchor instanceof HTMLAnchorElement)) {
      return;
    }
    anchor.href = paymentLinkUrl;
  });
})();
