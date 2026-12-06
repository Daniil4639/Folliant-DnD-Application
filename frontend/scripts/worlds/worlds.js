(() => {
    const E = CompanionCalendar.escape;
    const I = CompanionIcons.icon;
    const $ = selector => document.querySelector(selector);
    const dialog = $('#world-dialog'), content = $('#world-dialog-content');
    let worlds = [], official = null, selected = null, loading = 0;
    try { selected = JSON.parse(localStorage.getItem('companion.currentWorld')); } catch { selected = null; }

    async function api(path, options = {}) {
        const response = await fetch('/api/worlds' + path, {cache: 'no-store', ...options});
        if (response.status === 204) return null;
        let body = null;
        try { body = await response.json(); } catch { /* an empty or non-JSON error */ }
        if (!response.ok) throw new Error(typeof body?.detail === 'string' ? body.detail : 'Не удалось выполнить запрос');
        return body;
    }

    function shell(title, body) {
        content.innerHTML = '<div class="dialog-body world-dialog-body"><div class="dialog-top"><div><div class="dialog-category">' + I('globe') + ' МИРЫ FOLLIANT</div><h2>' + E(title) + '</h2></div><button class="icon-button" type="button" data-close aria-label="Закрыть">' + I('close') + '</button></div><p class="form-error" id="world-dialog-error" role="alert" hidden></p>' + body + '</div>';
        content.querySelector('[data-close]').onclick = () => dialog.close();
        if (!dialog.open) dialog.showModal();
    }

    function error(message) {
        const target = $('#world-dialog-error');
        if (target) { target.textContent = message; target.hidden = !message; }
        else { $('#worlds-error').textContent = message; $('#worlds-error').hidden = !message; }
    }

    async function load() {
        const token = ++loading;
        $('#worlds-grid').setAttribute('aria-busy', 'true');
        try {
            [worlds, official] = await Promise.all([api(''), api('/official')]);
            if (token !== loading) return;
            $('#worlds-error').hidden = true;
            render();
            if (selected && worlds.some(w => w.id === selected)) await showEntry(selected);
            else { selected = null; localStorage.removeItem('companion.currentWorld'); $('#world-entry').hidden = true; }
        } catch (exc) {
            if (token !== loading) return;
            $('#worlds-error').textContent = exc.message;
            $('#worlds-error').hidden = false;
        } finally {
            if (token === loading) $('#worlds-grid').setAttribute('aria-busy', 'false');
        }
    }

    function render() {
        const grid = $('#worlds-grid');
        $('#worlds-list-heading').hidden = !worlds.length;
        grid.innerHTML = worlds.length ? worlds.map(w =>
            '<article class="world-row' + (w.id === selected ? ' selected' : '') + '"><span class="world-row-emblem">' + I('globe') + '</span><div class="world-row-copy"><span class="eyebrow">' + (w.is_official ? 'ОФИЦИАЛЬНЫЙ МИР' : w.source_type === 'github' ? 'МИР ИЗ GITHUB' : 'ЛОКАЛЬНЫЙ МИР') + '</span><h3>' + E(w.title) + '</h3><p>Версия: <strong>' + E(w.active_version || 'не выбрана') + '</strong></p></div><div class="world-row-actions"><button class="button world-sage-button" data-open="' + E(w.id) + '">Перейти</button><button class="button" data-versions="' + E(w.id) + '">Версии</button>' + (w.source_type === 'github' ? '<button class="button" data-updates="' + E(w.id) + '">Проверить теги</button>' : '') + '</div></article>'
        ).join('') : '<div class="worlds-empty"><span class="worlds-empty-icon">' + I('globe') + '</span><h3>Здесь появятся ваши миры</h3><p>Скачайте архив Нокселя или добавьте свой мир, чтобы начать собирать коллекцию.</p><button class="button primary" id="world-empty-add">Открыть библиотеку</button></div>';
        grid.querySelectorAll('[data-open]').forEach(button => button.onclick = () => openWorld(button.dataset.open));
        grid.querySelectorAll('[data-versions]').forEach(button => button.onclick = () => openVersions(button.dataset.versions));
        grid.querySelectorAll('[data-updates]').forEach(button => button.onclick = () => {
            const world = worlds.find(item => item.id === button.dataset.updates);
            if (world) openTags(world.repository_url, world.id);
        });
        grid.querySelector('#world-empty-add')?.addEventListener('click', openLibrary);
    }

    async function showEntry(id) {
        try {
            const doc = await api('/' + encodeURIComponent(id) + '/entry');
            $('#world-entry-title').textContent = doc.title;
            $('#world-entry-content').textContent = doc.content.replace(/^---\s*\n[\s\S]*?\n---\s*\n/, '').trim();
            $('#world-entry').hidden = false;
            $('#world-versions-open').onclick = () => openVersions(id);
        } catch (exc) {
            $('#world-entry').hidden = true;
            $('#worlds-error').textContent = exc.message;
            $('#worlds-error').hidden = false;
        }
    }

    async function openWorld(id) {
        selected = id;
        localStorage.setItem('companion.currentWorld', JSON.stringify(id));
        if (dialog.open) dialog.close();
        render();
        await showEntry(id);
        $('#world-entry').scrollIntoView({behavior: 'smooth', block: 'start'});
    }

    function openLibrary() {
        const installedOfficial = worlds.find(w => w.is_official);
        shell('Библиотека миров',
            '<p class="world-dialog-intro">Выберите мир для своего следующего приключения.</p>' +
            '<div class="world-feature"><img src="../resources/Map.png" alt="Нарисованная карта мира Ноксель"><div class="world-feature-content"><div class="world-feature-title"><h3>Ноксель</h3><span>Официальный мир</span></div><p>Карта, истории и персонажи авторского фэнтезийного мира.</p><button class="button world-sage-button" id="world-official-action">' + (installedOfficial ? 'Управлять версиями' : 'Выбрать версию и скачать') + '</button>' + (installedOfficial ? '<button class="button world-feature-update" id="world-official-update">Проверить теги</button>' : '') + '</div></div>' +
            '<div class="world-library-bottom"><div><span class="eyebrow">СВОИ ПРИКЛЮЧЕНИЯ</span><h3>Пользовательские миры</h3><p>Подключите репозиторий или загрузите ZIP-архив.</p></div><button class="button world-add-choice" id="world-add-choice">' + I('plus') + ' Добавить свой мир ' + I('chevron-right') + '</button></div>');
        $('#world-official-action').onclick = () => installedOfficial ? openVersions(installedOfficial.id) : openTags(official.repository_url);
        $('#world-official-update')?.addEventListener('click', () => openTags(official.repository_url, installedOfficial.id));
        $('#world-add-choice').onclick = openAdd;
    }

    function openAdd() {
        shell('Добавить мир',
            '<p class="world-dialog-intro">Выберите, откуда установить новый мир.</p>' +
            '<div class="world-source-list"><button class="world-source-option" id="world-add-github"><span class="world-source-icon">' + I('git-branch') + '</span><span><strong>Подключить репозиторий</strong><small>Установка версий по тегам GitHub</small></span>' + I('chevron-right') + '</button>' +
            '<button class="world-source-option" id="world-add-zip"><span class="world-source-icon">' + I('archive') + '</span><span><strong>Импортировать мир</strong><small>Загрузить ZIP-архив с компьютера</small></span>' + I('chevron-right') + '</button></div>' +
            '<div class="world-back-actions"><button class="button" id="world-add-back">' + I('chevron-left') + ' К библиотеке</button></div>');
        $('#world-add-github').onclick = openRepositoryForm;
        $('#world-add-zip').onclick = () => openZipForm();
        $('#world-add-back').onclick = openLibrary;
    }

    function openRepositoryForm() {
        shell('Подключить репозиторий',
            '<p class="world-dialog-intro">Укажите адрес публичного GitHub-репозитория. После этого выберите тег версии.</p>' +
            '<form id="world-repository-form" class="world-install-form"><label for="world-repository-url">Адрес репозитория</label><input id="world-repository-url" type="url" name="url" required placeholder="https://github.com/владелец/мир"><button class="button world-sage-button" type="submit">Найти версии</button></form>' +
            '<div class="world-back-actions"><button class="button" id="world-source-back">' + I('chevron-left') + ' К способам установки</button></div>');
        $('#world-source-back').onclick = openAdd;
        $('#world-repository-form').onsubmit = event => {
            event.preventDefault();
            openTags(new FormData(event.currentTarget).get('url'));
        };
    }

    function openZipForm(preselect = '') {
        const localOptions = worlds.filter(w => w.source_type === 'local').map(w =>
            '<option value="' + E(w.id) + '"' + (w.id === preselect ? ' selected' : '') + '>' + E(w.title) + '</option>').join('');
        shell('Импортировать мир',
            '<p class="world-dialog-intro">Выберите ZIP-пакет мира. Его документы и вложения будут сохранены локально.</p>' +
            '<form id="world-zip-form" class="world-install-form"><label for="world-zip-file">ZIP-архив</label><input id="world-zip-file" type="file" name="file" accept=".zip,application/zip" required><label for="world-zip-version">Название версии <small>необязательно, если указано в world.json</small></label><input id="world-zip-version" name="version" maxlength="128" placeholder="Например, v1.0.0"><label for="world-zip-target">Установить как</label><select id="world-zip-target" name="world_id"><option value="">Новый мир</option>' + localOptions + '</select><button class="button world-sage-button" type="submit">Импортировать ZIP</button></form>' +
            '<div class="world-back-actions"><button class="button" id="world-source-back">' + I('chevron-left') + ' К способам установки</button></div>');
        $('#world-source-back').onclick = preselect ? () => openVersions(preselect) : openAdd;
        $('#world-zip-form').onsubmit = async event => {
            event.preventDefault();
            const form = event.currentTarget, data = new FormData(form), file = data.get('file');
            if (!file?.size) return error('Выберите ZIP-файл');
            form.querySelector('button').disabled = true;
            try {
                const params = new URLSearchParams();
                if (data.get('version').trim()) params.set('version', data.get('version').trim());
                if (data.get('world_id')) params.set('world_id', data.get('world_id'));
                const result = await api('/import?' + params, {method: 'POST', headers: {'Content-Type': 'application/zip'}, body: file});
                await load();
                openVersions(result.world.id);
            } catch (exc) { error(exc.message); form.querySelector('button').disabled = false; }
        };
    }

    async function openVersions(id) {
        try {
            const world = worlds.find(w => w.id === id) || await api('/' + encodeURIComponent(id));
            const versions = await api('/' + encodeURIComponent(id) + '/versions');
            shell('Версии · ' + world.title,
                '<div class="world-version-list">' + versions.map(v => '<div class="world-version-row"><div><strong>' + E(v.version) + '</strong><small>' + (v.commit_sha ? E(v.commit_sha.slice(0, 8)) + ' · ' : '') + (v.id === world.active_version_id ? 'Активная' : 'Установлена') + '</small></div><div>' + (v.id === world.active_version_id ? '<span class="world-active-label">Выбрана</span>' : '<button class="button world-sage-button" data-activate="' + E(v.id) + '">Выбрать</button><button class="text-button" data-delete-version="' + E(v.id) + '">Удалить</button>') + '</div></div>').join('') + '</div>' +
                '<div class="dialog-actions"><button class="button danger" id="world-delete">Удалить мир</button><button class="button" id="world-add-version">' + (world.source_type === 'github' ? 'Проверить новые теги' : 'Добавить ZIP-версию') + '</button><button class="button" id="world-back">К библиотеке</button></div>');
            content.querySelectorAll('[data-activate]').forEach(button => button.onclick = async () => {
                try { await api('/' + encodeURIComponent(id) + '/active', {method: 'PATCH', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({version_id: button.dataset.activate})}); await load(); openVersions(id); } catch (exc) { error(exc.message); }
            });
            content.querySelectorAll('[data-delete-version]').forEach(button => button.onclick = async () => {
                if (!confirm('Удалить эту установленную версию?')) return;
                try { await api('/' + encodeURIComponent(id) + '/versions/' + encodeURIComponent(button.dataset.deleteVersion), {method: 'DELETE'}); await load(); openVersions(id); } catch (exc) { error(exc.message); }
            });
            $('#world-add-version').onclick = () => world.source_type === 'github' ? openTags(world.repository_url, id) : openZipForm(id);
            $('#world-back').onclick = () => openLibrary();
            $('#world-delete').onclick = async () => {
                if (!confirm('Удалить мир и все установленные версии?')) return;
                try {
                    await api('/' + encodeURIComponent(id), {method: 'DELETE'});
                    if (selected === id) { selected = null; localStorage.removeItem('companion.currentWorld'); }
                    await load(); openLibrary();
                } catch (exc) { error(exc.message); }
            };
        } catch (exc) { shell('Не удалось открыть версии', '<p class="form-error">' + E(exc.message) + '</p><button class="button" id="world-back">К библиотеке</button>'); $('#world-back').onclick = () => openLibrary(); }
    }

    async function openTags(repo, worldId = null, page = 1, previous = []) {
        shell('Версии из GitHub', '<p role="status">Ищем теги репозитория…</p>');
        try {
            const listing = await api('/github/tags?repository_url=' + encodeURIComponent(repo) + '&page=' + page);
            const installed = worldId ? await api('/' + encodeURIComponent(worldId) + '/versions') : [];
            const activeId = worlds.find(world => world.id === worldId)?.active_version_id;
            const tags = [...previous, ...listing.items];
            const missing = listing.next_page ? [] : installed.filter(v => !tags.some(t => t.name === v.version));
            shell('Версии из GitHub', '<p class="form-hint">' + E(repo) + '</p><div class="world-version-list">' + (tags.length ? tags.map(t => {
                const saved = installed.find(v => v.version === t.name && v.commit_sha === t.commit_sha);
                const moved = installed.some(v => v.version === t.name && v.commit_sha !== t.commit_sha);
                return '<div class="world-version-row"><div><strong>' + E(t.name) + '</strong><small>' + E(t.commit_sha.slice(0, 8)) + (moved ? ' · тег изменён' : '') + '</small></div>' + (saved ? '<span class="world-active-label">' + (saved.id === activeId ? 'Активная' : 'Установлена') + '</span>' : '<button class="button world-sage-button" data-install-tag="' + E(t.name) + '">Скачать</button>') + '</div>';
            }).join('') : '<p class="form-hint">В репозитории пока нет тегов.</p>') + missing.map(v => '<div class="world-version-row"><div><strong>' + E(v.version) + '</strong><small>Исходный тег удалён · версия осталась локально</small></div><span class="world-active-label">' + (v.id === activeId ? 'Активная' : 'Установлена') + '</span></div>').join('') + '</div><div class="dialog-actions"><button class="button" id="world-tags-back">Назад</button>' + (listing.next_page ? '<button class="button" id="world-tags-next">Ещё теги</button>' : '') + '</div>');
            $('#world-tags-back').innerHTML = I('chevron-left') + ' К библиотеке';
            $('#world-tags-back').onclick = () => openLibrary();
            $('#world-tags-next')?.addEventListener('click', () => openTags(repo, worldId, listing.next_page, tags));
            content.querySelectorAll('[data-install-tag]').forEach(button => button.onclick = async () => {
                button.disabled = true;
                button.textContent = 'Скачиваем…';
                try {
                    const result = await api('/github/install', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({repository_url: repo, tag: button.dataset.installTag, world_id: worldId})});
                    await load(); openVersions(result.world.id);
                } catch (exc) { error(exc.message); button.disabled = false; button.textContent = 'Повторить'; }
            });
        } catch (exc) {
            shell('Не удалось получить теги', '<p class="form-error">' + E(exc.message) + '</p><button class="button" id="world-tags-back">К библиотеке</button>');
            $('#world-tags-back').onclick = () => openLibrary();
        }
    }

    $('#world-library-open').onclick = () => openLibrary();
    window.CompanionWorlds = {load, openLibrary};
})();
