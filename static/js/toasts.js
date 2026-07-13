(function () {
    const ICONS = {
        success: 'bi-check-circle-fill',
        danger: 'bi-exclamation-octagon-fill',
        warning: 'bi-exclamation-triangle-fill',
        info: 'bi-info-circle-fill',
    };

    function resolveVariant(tags) {
        const tagList = (tags || '').split(/\s+/);
        if (tagList.includes('error')) return 'danger';
        if (tagList.includes('success')) return 'success';
        if (tagList.includes('warning')) return 'warning';
        return 'info';
    }

    function getContainer() {
        let container = document.getElementById('app-toast-container');
        if (!container) {
            container = document.createElement('div');
            container.id = 'app-toast-container';
            container.className = 'toast-container position-fixed top-0 end-0 p-3';
            container.style.zIndex = '2000';
            document.body.appendChild(container);
        }
        return container;
    }

    function showAppToast(message, variantOrTags) {
        if (!message) return;

        if (typeof bootstrap === 'undefined' || !bootstrap.Toast) {
            console.error('Bootstrap Toast unavailable:', message);
            window.alert(message);
            return;
        }

        const variant = ['success', 'danger', 'warning', 'info'].includes(variantOrTags)
            ? variantOrTags
            : resolveVariant(variantOrTags);
        const icon = ICONS[variant] || ICONS.info;
        const container = getContainer();
        const toastEl = document.createElement('div');
        toastEl.className = `toast app-toast text-bg-${variant} border-0`;
        toastEl.setAttribute('role', 'alert');
        toastEl.setAttribute('aria-live', 'assertive');
        toastEl.setAttribute('aria-atomic', 'true');

        const flex = document.createElement('div');
        flex.className = 'd-flex';

        const body = document.createElement('div');
        body.className = 'toast-body d-flex align-items-start gap-2';

        const iconEl = document.createElement('i');
        iconEl.className = `bi ${icon} flex-shrink-0`;

        const textEl = document.createElement('span');
        textEl.textContent = message;

        body.append(iconEl, textEl);

        const closeBtn = document.createElement('button');
        closeBtn.type = 'button';
        closeBtn.className = 'btn-close btn-close-white me-2 m-auto';
        closeBtn.setAttribute('data-bs-dismiss', 'toast');
        closeBtn.setAttribute('aria-label', 'Close');

        flex.append(body, closeBtn);
        toastEl.append(flex);

        container.appendChild(toastEl);
        const toast = new bootstrap.Toast(toastEl, { autohide: true, delay: 8000 });
        toastEl.addEventListener('hidden.bs.toast', () => toastEl.remove());
        toast.show();
    }

    function showDjangoMessages() {
        const root = document.getElementById('django-flash-messages');
        if (!root) return;
        root.querySelectorAll('.django-flash-message').forEach((node) => {
            const text = node.textContent.trim();
            const tags = node.dataset.tags || 'info';
            if (text) showAppToast(text, tags);
            node.remove();
        });
        root.remove();
    }

    window.showAppToast = showAppToast;

    function init() {
        showDjangoMessages();
    }

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', init);
    } else {
        init();
    }
})();
