import { createHandler } from './handler.mjs';
import { loadLiveData } from './live.mjs';
import { loadStatus } from './status.mjs';
import { createSiteContext, requireUser } from './_qoder/backend.mjs';

const handler = createHandler(loadStatus, loadLiveData);

Deno.serve(async (request) => {
  try {
    const context = createSiteContext(request);
    requireUser(context);
    return await handler(request);
  } catch (error) {
    const status = error?.status === 403 ? 403 : 401;
    return Response.json({ ok: false, error: status === 403 ? 'forbidden' : 'unauthorized' }, { status });
  }
});
