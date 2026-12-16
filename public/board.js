(function () {
    function asDialog(node) {
        return node instanceof HTMLDialogElement ? node : null;
    }

    function show(dialog) {
        if (typeof dialog.showModal === "function") {
            if (!dialog.open) {
                dialog.showModal();
            }
        } else {
            dialog.setAttribute("open", "");
        }
        var field = dialog.querySelector("[data-autofocus]")
            || dialog.querySelector("input:not([type='hidden']):not([type='file']), textarea")
            || dialog.querySelector("input[type='file']");
        if (field instanceof HTMLElement) {
            field.focus();
        }
    }

    document.querySelectorAll("button[data-stop-key]").forEach(function (button) {
        button.addEventListener("click", function () {
            var dialog = asDialog(document.getElementById("stop-dialog"));
            if (!dialog) {
                return;
            }
            var key = button.getAttribute("data-stop-key") || "";
            var input = dialog.querySelector("input[name='key']");
            if (input instanceof HTMLInputElement) {
                input.value = key;
            }
            var name = dialog.querySelector("[data-stop-name]");
            if (name) {
                name.textContent = key;
            }
            show(dialog);
        });
    });

    document.querySelectorAll("button[data-open-dialog]").forEach(function (button) {
        button.addEventListener("click", function () {
            var dialog = asDialog(document.getElementById(button.getAttribute("data-open-dialog") || ""));
            if (dialog) {
                show(dialog);
            }
        });
    });

    document.querySelectorAll("[data-close-dialog]").forEach(function (button) {
        button.addEventListener("click", function () {
            var dialog = asDialog(button.closest("dialog"));
            if (dialog) {
                dialog.close();
            }
        });
    });

    document.querySelectorAll("dialog.modal").forEach(function (dialog) {
        dialog.addEventListener("click", function (event) {
            if (event.target !== dialog) {
                return;
            }
            var rect = dialog.getBoundingClientRect();
            var outside = event.clientX < rect.left || event.clientX > rect.right
                || event.clientY < rect.top || event.clientY > rect.bottom;
            if (outside) {
                dialog.close();
            }
        });
    });

    var initial = document.body.getAttribute("data-dialog");
    if (initial) {
        var dialog = asDialog(document.getElementById(initial));
        if (dialog) {
            show(dialog);
        }
    }
})();
