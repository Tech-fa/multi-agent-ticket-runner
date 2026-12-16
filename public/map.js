// Map page explorer: select an item to see its context and highlight what it builds on and what needs it.
(function () {
    'use strict';
    var node = document.getElementById('map-data');
    if (!node) { return; }
    var data = JSON.parse(node.textContent || '{}');
    var items = {};
    (data.items || []).forEach(function (i) { items[i.id] = i; });
    var glossary = {};
    (data.glossary || []).forEach(function (g) { glossary[g.term] = g.definition; });
    var critical = new Set(data.critical || []);
    var statusLabel = { todo: 'to do', in_progress: 'in progress', in_review: 'in review', need_help: 'blocked', done: 'done' };
    var buttons = Array.prototype.slice.call(document.querySelectorAll('button.item'));
    var panel = document.getElementById('map-panel');
    var explore = document.getElementById('explore');
    if (!panel) { return; }

    function el(tag, cls, text) {
        var e = document.createElement(tag);
        if (cls) { e.className = cls; }
        if (text !== undefined) { e.textContent = text; }
        return e;
    }
    function slug(t) { return 'g-' + t.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, ''); }
    function refLink(id) {
        var a = el('a', 'ref st-' + (items[id] ? items[id].st : 'missing'), id);
        a.href = '#' + id;
        a.dataset.id = id;
        return a;
    }
    function refList(ids) {
        if (!ids.length) { return el('p', 'muted', 'Nothing'); }
        var ul = el('ul');
        ids.forEach(function (id) {
            var li = el('li');
            li.appendChild(refLink(id));
            li.appendChild(document.createTextNode(' ' + (items[id] ? items[id].t : '') + ' '));
            if (items[id]) { li.appendChild(el('span', 'st-text st-' + items[id].st, '(' + (statusLabel[items[id].st] || items[id].st) + ')')); }
            ul.appendChild(li);
        });
        return ul;
    }
    function section(dl, title, content) {
        dl.appendChild(el('dt', null, title));
        var dd = el('dd');
        if (typeof content === 'string') { dd.textContent = content; } else { dd.appendChild(content); }
        dl.appendChild(dd);
    }

    function render(id) {
        var i = items[id];
        if (!i) { return; }
        var up = new Set(i.dep), down = new Set(i.nb);
        buttons.forEach(function (b) {
            var x = b.dataset.id;
            b.classList.toggle('sel', x === id);
            b.classList.toggle('up', up.has(x));
            b.classList.toggle('down', down.has(x));
            b.setAttribute('aria-pressed', x === id ? 'true' : 'false');
        });
        panel.replaceChildren();
        panel.appendChild(el('p', 'eyebrow', i.id + ' · Phase ' + i.p));
        panel.appendChild(el('h3', null, i.t));
        var meta = el('p', 'tags');
        [i.e + ' ' + (data.epics[i.e] || ''), i.pr, i.d + ' days', i.ac + ' acceptance criteria', statusLabel[i.st] || i.st].forEach(function (t) { meta.appendChild(el('span', 'tag', t)); });
        if (critical.has(i.id)) { meta.appendChild(el('span', 'tag tag-crit', 'critical path')); }
        panel.appendChild(meta);
        var dl = el('dl');
        if (i.goal) { section(dl, 'Goal', i.goal); }
        if (i.why) { section(dl, 'Why', i.why); }
        if (i.pv) { section(dl, 'Provides', i.pv); }
        section(dl, 'Builds on', refList(i.dep));
        section(dl, 'Needed by', refList(i.nb));
        if (i.terms.length) {
            var terms = el('span', 'terms');
            i.terms.forEach(function (t) {
                var a = el('a', null, t);
                a.href = '#' + slug(t);
                a.title = glossary[t] || '';
                terms.appendChild(a);
            });
            section(dl, 'Terms', terms);
        }
        panel.appendChild(dl);
        var more = el('p', 'muted');
        more.appendChild(document.createTextNode('Acceptance criteria and definition of done: '));
        var link = el('a', null, 'open the card');
        link.href = 'index.php?project=' + encodeURIComponent(data.project_id || '') + '#card-' + i.id;
        more.appendChild(link);
        more.appendChild(document.createTextNode(' or '));
        var edit = el('a', null, 'edit it');
        edit.href = 'index.php?project=' + encodeURIComponent(data.project_id || '') + '&edit=' + encodeURIComponent(i.id) + '#editor';
        more.appendChild(edit);
        panel.appendChild(more);
    }
    function go(id, scroll) {
        if (!items[id]) { return; }
        render(id);
        if (location.hash !== '#' + id) {
            try { history.replaceState(null, '', '#' + id); } catch (e) { /* ignore */ }
        }
        if (scroll && explore) {
            var reduce = window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
            explore.scrollIntoView({ behavior: reduce ? 'auto' : 'smooth', block: 'start' });
        }
    }

    document.addEventListener('click', function (e) {
        var b = e.target.closest('button.item');
        if (b) { go(b.dataset.id, false); return; }
        var a = e.target.closest('a.ref');
        if (a && a.dataset.id && items[a.dataset.id]) { e.preventDefault(); go(a.dataset.id, true); }
    });

    var q = document.getElementById('map-q');
    var epic = document.getElementById('map-epic');
    function filter() {
        var text = (q.value || '').trim().toLowerCase();
        var ep = epic.value;
        buttons.forEach(function (b) {
            var i = items[b.dataset.id];
            var hay = (i.id + ' ' + i.t + ' ' + i.s + ' ' + i.goal + ' ' + i.why + ' ' + i.pv).toLowerCase();
            b.classList.toggle('dim', !((!ep || i.e === ep) && (!text || hay.indexOf(text) !== -1)));
        });
    }
    if (q && epic) { q.addEventListener('input', filter); epic.addEventListener('change', filter); }

    var gq = document.getElementById('map-gq');
    var gloss = document.getElementById('map-gloss');
    if (gq && gloss) {
        gq.addEventListener('input', function () {
            var text = gq.value.trim().toLowerCase();
            Array.prototype.forEach.call(gloss.children, function (d) { d.hidden = text !== '' && d.textContent.toLowerCase().indexOf(text) === -1; });
        });
    }

    window.addEventListener('hashchange', function () { var h = location.hash.slice(1); if (items[h]) { go(h, true); } });
    var start = location.hash.slice(1);
    if (items[start]) { go(start, true); } else if (data.critical && data.critical.length) { render(data.critical[0]); }
})();
