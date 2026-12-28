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
});
