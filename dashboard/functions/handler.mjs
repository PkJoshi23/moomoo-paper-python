export function createHandler(loadStatus, loadLiveData) {
  return async function handler(request) {
    const pathname = new URL(request.url).pathname;
    const relativePath = pathname.replace(
      /^\/(?:functions\/v1\/)?app(?:-d[0-9a-f]{32})?(?=\/|$)/,
      '',
    ) || '/';

    if (relativePath !== '/api/status' && relativePath !== '/api/live') {
      return Response.json({ ok: false, error: 'not_found' }, { status: 404 });
    }
    if (request.method !== 'GET') {
      return Response.json({ ok: false, error: 'method_not_allowed' }, { status: 405, headers: { Allow: 'GET' } });
    }

    if (relativePath === '/api/live') {
      try {
        const live = await loadLiveData();
        return Response.json({ ok: true, ...live }, { headers: { 'Cache-Control': 'no-store' } });
      } catch {
        return Response.json({ ok: false, error: 'live_data_unavailable' }, { status: 503, headers: { 'Cache-Control': 'no-store' } });
      }
    }

    try {
      const live = await loadStatus();
      return Response.json({ ok: true, live }, { headers: { 'Cache-Control': 'no-store' } });
    } catch (error) {
      const denied = error?.status === 401 || error?.status === 403;
      return Response.json({
        ok: false,
        error: denied ? 'access_denied' : 'live_status_unavailable',
      }, { status: denied ? 403 : 503, headers: { 'Cache-Control': 'no-store' } });
    }
  };
}
