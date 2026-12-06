(() => {
    const form = document.querySelector('#world-storage-form');
    const path = document.querySelector('#world-storage-path');
    const size = document.querySelector('#world-storage-size');
    const message = document.querySelector('#world-storage-message');
    const button = form.querySelector('button');

    function formatSize(bytes) {
        if (!Number.isFinite(bytes) || bytes < 0) return '—';
        const units = ['Б', 'КБ', 'МБ', 'ГБ'];
        let value = bytes, unit = 0;
        while (value >= 1024 && unit < units.length - 1) { value /= 1024; unit++; }
        return new Intl.NumberFormat('ru-RU', {maximumFractionDigits: unit ? 2 : 0}).format(value) + ' ' + units[unit];
    }

    function show(data) {
        path.value = data.path;
        size.textContent = 'Размер содержимого: ' + formatSize(data.size_bytes) + ' · документы и вложения';
        path.disabled = button.disabled = data.locked;
        if (data.locked) message.textContent = 'Путь задан в конфигурации сервера.';
    }

    async function request(options) {
        const response = await fetch('/api/worlds/storage', {cache: 'no-store', ...options});
        const data = await response.json();
        if (!response.ok) throw new Error(typeof data.detail === 'string' ? data.detail : 'Не удалось изменить каталог');
        return data;
    }

    async function load() {
        try { show(await request()); }
        catch (error) { size.textContent = 'Не удалось узнать размер содержимого'; message.textContent = error.message; }
    }

    form.onsubmit = async event => {
        event.preventDefault();
        button.disabled = true;
        message.textContent = 'Проверяем место и переносим файлы…';
        try {
            const result = await request({method: 'PATCH', headers: {'Content-Type': 'application/json'},
                body: JSON.stringify({path: path.value})});
            show(result);
            message.textContent = result.warning || 'Файлы перенесены. Новый путь сохранён.';
        } catch (error) { message.textContent = error.message; }
        finally { if (!path.disabled) button.disabled = false; }
    };

    window.CompanionWorldStorage = {load};
})();
