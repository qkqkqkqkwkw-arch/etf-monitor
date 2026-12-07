(function () {
  var ENDPOINTS = {
    '6dF7CR0cJll8IDp5tObuzF': {
      full: './data/daily.json',
      lite: './data/daily-30.json'
    },
    'jDyCXGWy3hbMbHl7nzSta9': {
      full: './data/cot.json',
      lite: './data/cot.json'
    }
  };

  var inflight = {};

  function fetchJson(url) {
    var bucket = Math.floor(Date.now() / 60000);
    var key = url + '?_=' + bucket;
    if (!inflight[key]) {
      inflight[key] = fetch(key, { cache: 'no-cache' })
        .then(function (res) {
          if (!res.ok) throw new Error('HTTP ' + res.status + ' for ' + url);
          return res.json();
        })
        .catch(function (err) {
          delete inflight[key];
          throw err;
        });
    }
    return inflight[key];
  }

  function query(opts) {
    opts = opts || {};
    var id = opts.databaseId;
    var cfg = ENDPOINTS[id];
    if (!cfg) {
      return Promise.reject(new Error('Unknown databaseId: ' + id));
    }
    var pageSize = typeof opts.pageSize === 'number' && opts.pageSize > 0 ? opts.pageSize : 200;
    var url = pageSize <= 30 ? cfg.lite : cfg.full;

    return fetchJson(url).then(function (payload) {
      var rows = Array.isArray(payload)
        ? payload
        : (payload && payload.results) || (payload && payload.data && payload.data.results) || [];
      if (opts.sorts && opts.sorts.length && opts.sorts[0].direction === 'ascending') {
        rows = rows.slice().reverse();
      }
      return {
        results: rows.slice(0, pageSize),
        hasMore: false,
        nextCursor: null
      };
    });
  }

  window.__SMART_PAGE__ = window.__SMART_PAGE__ || {};
  window.__SMART_PAGE__.database = { query: query };
})();
