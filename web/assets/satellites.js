(() => {
  const directory = $('satellites-list');
  const history = $('satellite-pass-list');
  if (!directory && !history) return;

  const identity = new URLSearchParams(location.search).get('identity');
  const batchSize = 10;
  const collator = new Intl.Collator('en', {numeric: true, sensitivity: 'base'});
  let groups = [];
  let limit = batchSize;
  let revision;
  let loading = false;

  function summarize(all) {
    const satellites = new Map();
    for (const group of all) {
      let satellite = satellites.get(group.identity);
      if (!satellite) {
        satellite = {identity: group.identity, name: group.name, passes: 0,
          messages: 0, lastHeard: group.items[0]?.received_at};
        satellites.set(group.identity, satellite);
      }
      satellite.passes += 1;
      satellite.messages += group.items.length;
      const received = group.items[0]?.received_at;
      if (received && (!satellite.lastHeard || received > satellite.lastHeard)) {
        satellite.lastHeard = received;
        satellite.name = group.name;
      }
    }
    return [...satellites.values()].sort((a, b) =>
      collator.compare(a.name, b.name) || collator.compare(a.identity, b.identity));
  }

  function renderDirectory() {
    const satellites = summarize(groups);
    $('satellites-count').textContent = `${satellites.length} satellites`;
    directory.innerHTML = satellites.map(satellite => {
      const url = `satellite.html?${new URLSearchParams({identity: satellite.identity})}`;
      return `<a class="satellite-directory-link" href="${esc(url)}">
        <strong>${esc(satellite.name)}</strong>
        <span>${esc(satellite.identity.replace(/^norad:/, 'NORAD ').replace(/^rf:/, 'RF ID '))}</span>
        <small>${satellite.passes} ${satellite.passes === 1 ? 'pass' : 'passes'} · ${satellite.messages} ${satellite.messages === 1 ? 'message' : 'messages'} · Last heard ${esc(fmtDate(satellite.lastHeard))}</small>
        <b aria-hidden="true">→</b>
      </a>`;
    }).join('') || '<div class="empty">No satellites have been heard yet.</div>';
  }

  function renderHistory() {
    const matches = groups.filter(group => group.identity === identity);
    const more = $('satellite-more');
    if (!matches.length) {
      $('satellite-title').textContent = 'Satellite not found';
      $('satellite-summary').textContent = 'This satellite has no public messages in the archive.';
      $('satellite-pass-count').textContent = '0 passes';
      history.innerHTML = '<div class="empty">No matching satellite receptions.</div>';
      more.hidden = true;
      return;
    }
    const name = matches[0].name;
    const messageCount = matches.reduce((count, group) => count + group.items.length, 0);
    $('satellite-title').textContent = name;
    document.title = `${name} · Ground Station`;
    $('satellite-summary').textContent = `${messageCount} ${messageCount === 1 ? 'message' : 'messages'} across ${matches.length} ${matches.length === 1 ? 'pass' : 'passes'}, newest first.`;
    $('satellite-pass-count').textContent = `${matches.length} ${matches.length === 1 ? 'pass' : 'passes'}`;
    history.innerHTML = passCards(passEvents(matches.slice(0, limit))) ||
      '<div class="empty">No matching satellite receptions.</div>';
    more.hidden = limit >= matches.length;
  }

  async function update() {
    if (document.hidden || loading) return;
    loading = true;
    try {
      const feed = await getJSON(LATEST_URL);
      const next = JSON.stringify([feed.updated_at, feed.total_messages]);
      if (revision !== next) {
        groups = await archiveGroups(feed);
        if (directory) renderDirectory();
        else renderHistory();
        revision = next;
      }
      $(directory ? 'satellites-status' : 'satellite-status').textContent = '';
    } catch (error) {
      console.error(error);
      if (!groups.length) {
        $(directory ? 'satellites-count' : 'satellite-pass-count').textContent = 'Archive unavailable';
      }
      $(directory ? 'satellites-status' : 'satellite-status').textContent =
        'Could not load archive updates. Retrying shortly.';
    } finally {
      loading = false;
    }
  }

  if (history) $('satellite-more').addEventListener('click', () => {
    limit += batchSize;
    renderHistory();
  });
  document.addEventListener('visibilitychange', update);
  update();
  setInterval(update, REFRESH_INTERVAL_MS);
})();
