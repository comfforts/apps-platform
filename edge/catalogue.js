const grid = document.querySelector(".catalogue-grid");

/** Keep the details panel, button state, and card layout in sync. */
function setExpanded({ card, button, details }, expanded) {
    card.toggleAttribute("data-expanded", expanded);
    button.setAttribute("aria-expanded", String(expanded));
    button.textContent = expanded ? "−" : "+";
    details.hidden = !expanded;
}

if (grid) {
    let openCard = null;

    for (const button of grid.querySelectorAll(".catalogue-toggle")) {
        const card = button.closest(".catalogue-card");
        const details = document.getElementById(button.getAttribute("aria-controls"));
        if (!card || !details || !card.contains(details)) continue;

        const entry = { card, button, details };
        button.addEventListener("click", () => {
            const wasOpen = openCard === entry;
            if (openCard) setExpanded(openCard, false);

            openCard = wasOpen ? null : entry;
            if (openCard) setExpanded(openCard, true);
            button.focus();
        });
        button.hidden = false;
    }

    grid.addEventListener("keydown", event => {
        if (event.key !== "Escape" || !openCard) return;

        event.preventDefault();
        setExpanded(openCard, false);
        openCard.button.focus();
        openCard = null;
    });
}
