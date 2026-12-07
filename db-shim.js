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

  function fetchNoStore(url, forceFresh) {
    if (!forceFresh && inflight[url]) {
      return inflight[url];
    }
    var reqUrl = url + (url.indexOf('?') >= 0 ? '&' : '?') + '_=' + Date.now();
    var p = fetch(reqUrl, { cache: 'no-store' })
      .then(function (res) {
        if (!res.ok) throw new Error('HTTP ' + res.status + ' for ' + url);
        return res.json();
      })
      .finally(function () {
        setTimeout(function () {
          if (inflight[url] === p) delete inflight[url];
        }, 1500);
      });
    inflight[url] = p;
    return p;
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

    return fetchNoStore(url, !!opts.forceFresh).then(function (payload) {
      var rows = Array.isArray(payload)
        ? payload
        : (payload && payload.results) || (payload && payload.data && payload.data.results) || [];
      if (opts.sorts && opts.sorts.length && opts.sorts[0].direction === 'ascending') {
        rows = rows.slice().reverse();
      }
      return {
        results: rows.slice(0, pageSize),
        hasMore: false,
        nextCursor: null,
        syncedAt: payload && payload.syncedAt ? payload.syncedAt : null
      };
    });
  }

  function meta(forceFresh) {
    return fetchNoStore('./data/meta.json', !!forceFresh);
  }

  function formatBjtHHMM(metaObj, fallbackRow) {
    if (metaObj && metaObj.bjtTime) {
      return String(metaObj.bjtTime).slice(0, 16);
    }
    if (metaObj && metaObj.syncedAt) {
      var dt = new Date(metaObj.syncedAt);
      if (!isNaN(dt.getTime())) {
        var b = new Date(dt.getTime() + 8 * 3600 * 1000);
        return (
          b.getUTCFullYear() + '-' +
          ('0' + (b.getUTCMonth() + 1)).slice(-2) + '-' +
          ('0' + b.getUTCDate()).slice(-2) + ' ' +
          ('0' + b.getUTCHours()).slice(-2) + ':' +
          ('0' + b.getUTCMinutes()).slice(-2)
        );
      }
    }
    if (fallbackRow) {
      var d = String(fallbackRow['日期'] || '').slice(0, 10);
      var t = String(fallbackRow['生成时间'] || '').slice(0, 5);
      return (d && t) ? (d + ' ' + t) : (d || '—');
    }
    return '—';
  }

  window.__SMART_PAGE__ = window.__SMART_PAGE__ || {};
  window.__SMART_PAGE__.database = { query: query };
  window.__SMART_PAGE__.meta = meta;
  window.__SMART_PAGE__.formatBjtHHMM = formatBjtHHMM;
})();
