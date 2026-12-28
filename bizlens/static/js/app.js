/* BizLens - Minimal progressive enhancement (no external dependencies) */

document.addEventListener("DOMContentLoaded", function () {
  // Mobile sidebar toggle
  const menuToggle = document.querySelector("[data-menu-toggle]");
  const sidebar = document.querySelector("[data-sidebar]");
  if (menuToggle && sidebar) {
    menuToggle.addEventListener("click", function () {
      const isOpen = sidebar.classList.toggle("open");
      menuToggle.setAttribute("aria-expanded", String(isOpen));
    });
  }

  // Confirmation dialogs for destructive actions
  document.querySelectorAll("form[data-confirm]").forEach(function (form) {
    form.addEventListener("submit", function (event) {
      const message = form.getAttribute("data-confirm") || "Are you sure?";
      if (!window.confirm(message)) {
        event.preventDefault();
      }
    });
  });

  // Sales form: auto-fill list selling price when a product is selected
  const saleProductSelect = document.querySelector("[data-sale-product]");
  const salePriceInput = document.querySelector("[data-sale-price]");
  if (saleProductSelect && salePriceInput) {
    saleProductSelect.addEventListener("change", function () {
      const selected = saleProductSelect.options[saleProductSelect.selectedIndex];
      if (!selected) {
        return;
      }
      const price = selected.getAttribute("data-price");
      if (price !== null && price !== "") {
        salePriceInput.value = price;
      }
    });
  }

  // Purchase form: prefill current unit/extra cost when selecting a product
  const purchaseProductSelect = document.querySelector("[data-purchase-product]");
  const purchaseUnitCost = document.querySelector("[data-purchase-unit-cost]");
  const purchaseExtraCost = document.querySelector("[data-purchase-extra-cost]");
  if (purchaseProductSelect && purchaseUnitCost && purchaseExtraCost) {
    purchaseProductSelect.addEventListener("change", function () {
      const selected = purchaseProductSelect.options[purchaseProductSelect.selectedIndex];
      if (!selected || !selected.value) {
        return;
      }
      const unitCost = selected.getAttribute("data-unit-cost");
      const extraCost = selected.getAttribute("data-extra-cost");
      if (unitCost !== null && unitCost !== "") {
        purchaseUnitCost.value = unitCost;
      }
      if (extraCost !== null && extraCost !== "") {
        purchaseExtraCost.value = extraCost;
      }
    });
  }

  // Discount simulator: fill product cost/price inputs from selected catalog item
  const simProductSelect = document.querySelector("[data-sim-product]");
  if (simProductSelect) {
    const purchaseInput = document.getElementById("sim_purchase_cost");
    const extraInput = document.getElementById("sim_extra_cost");
    const priceInput = document.getElementById("sim_selling_price");

    simProductSelect.addEventListener("change", function () {
      const selected = simProductSelect.options[simProductSelect.selectedIndex];
      if (!selected || !selected.value) {
        return;
      }
      if (purchaseInput) {
        purchaseInput.value = selected.getAttribute("data-purchase-cost") || "0.00";
      }
      if (extraInput) {
        extraInput.value = selected.getAttribute("data-extra-cost") || "0.00";
      }
      if (priceInput) {
        priceInput.value = selected.getAttribute("data-selling-price") || "0.00";
      }
    });
  }

  // Edit product form: live variance preview vs. expected system stock
  const stockInput = document.querySelector("[data-expected-stock]");
  const varianceBadge = document.querySelector("[data-variance-preview]");
  const reasonSelect = document.querySelector("[data-adjustment-reason]");
  if (stockInput && varianceBadge) {
    const baseline = Number.parseInt(stockInput.getAttribute("data-expected-stock") || "0", 10);

    function updateVariance() {
      const raw = stockInput.value.trim();
      if (!/^\d+$/.test(raw)) {
        varianceBadge.className = "badge badge-warning";
        varianceBadge.textContent = "Enter a whole number";
        return;
      }
      const nextVal = Number.parseInt(raw, 10);
      const diff = nextVal - baseline;
      if (diff === 0) {
        varianceBadge.className = "badge badge-neutral";
        varianceBadge.textContent = "No change (0)";
        if (reasonSelect) {
          reasonSelect.removeAttribute("required");
        }
      } else if (diff > 0) {
        varianceBadge.className = "badge badge-success";
        varianceBadge.textContent = "Variance: +" + String(diff) + " (" + String(baseline) + " \u2192 " + String(nextVal) + ")";
        if (reasonSelect) {
          reasonSelect.setAttribute("required", "required");
        }
      } else {
        varianceBadge.className = "badge badge-danger";
        varianceBadge.textContent = "Variance: " + String(diff) + " (" + String(baseline) + " \u2192 " + String(nextVal) + ")";
        if (reasonSelect) {
          reasonSelect.setAttribute("required", "required");
        }
      }
    }

    stockInput.addEventListener("input", updateVariance);
    stockInput.addEventListener("change", updateVariance);
    updateVariance();
  }
});
