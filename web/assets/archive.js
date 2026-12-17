// Use the same card and pass URL as the dashboard, including for historical passes.
(() => {
  const filter = $('archive-filter'), more = $('archive-more');
  const batchSize = 24;
  let groups = [], limit = batchSize, revision, loading = false;

  function render() {
    const query = filter.value.trim().toLowerCase();
    const matches = groups.filter(group => !query ||
      [group.name, group.identity].join(' ').toLowerCase().includes(query) ||
      group.items.some(m => [m.id, m.protocol, m.decoder_name, m.decoded_message,
        m.received_at, frequency(m.frequency_hz), mediaLabel(m)].join(' ').toLowerCase().includes(query)));
    const visible = matches.slice(0, limit);
    $('archive-count').textContent = matches.length + (matches.length === 1 ? ' message' : ' messages');
    $('archive-list').innerHTML = passCards(passEvents(visible)) ||
      '<div class="empty">No matching satellite passes.</div>';
    more.hidden = limit >= matches.length;
  }

  async function update() {
    if (document.hidden || loading) return;
    loading = true;
    try {
      const feed = await getJSON(LATEST_URL);
      const next = JSON.stringify([feed.updated_at,feed.total_messages]);
      if (revision !== next) {
        const archive = await getJSON('data/public/passes.json');
        if (archive.passes.reduce((n,g)=>n+g.items.length,0) !== feed.total_messages)
          throw Error('Archive publication in progress');
        groups = archive.passes;
        render();
        revision = next;
      }
      $('archive-load-status').textContent = '';
    } catch (error) {
      console.error(error);
      if (!groups.length) $('archive-count').textContent = 'Archive unavailable';
      $('archive-load-status').textContent = 'Could not load archive updates. Retrying shortly.';
    } finally { loading = false; }
  }

  filter.addEventListener('input', () => { limit = batchSize; render(); });
  more.addEventListener('click', () => { limit += batchSize; render(); });
  document.addEventListener('visibilitychange', update);
  update();
  setInterval(update, REFRESH_INTERVAL_MS);
})();
