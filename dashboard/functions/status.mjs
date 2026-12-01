import { createCloudAgentsClient } from './cloud-agents.mjs';

const client = createCloudAgentsClient({ origin: 'https://api.qoder.com' });
const agentId = 'agent_00x17e7m3n474x9p552c';
const sessionId = 'sess_00x17feyp9qm90v1bv9m';

const asObject = (value) => value && typeof value === 'object' && !Array.isArray(value) ? value : null;
const asString = (value, fallback = '') => typeof value === 'string' ? value : fallback;
const asNumber = (value) => typeof value === 'number' && Number.isFinite(value) ? value : 0;

function projectSession(session) {
  const item = asObject(session);
  if (!item || typeof item.id !== 'string') return null;
  return {
    id: item.id,
    title: asString(item.title, item.id),
    status: asString(item.status, 'unknown'),
    result: asString(item.outcome),
    created_at: asString(item.created_at),
    updated_at: asString(item.updated_at),
    credits: asNumber(item.usage?.total_credits),
  };
}

export async function loadStatus() {
  const requests = await Promise.allSettled([
    client.request(`/api/v1/cloud/agents/${agentId}`),
    client.request(`/api/v1/cloud/sessions/${sessionId}`),
    client.request(`/api/v1/cloud/sessions?agent_id=${agentId}&limit=20`),
  ]);

  const [agentResult, sessionResult, listResult] = requests;
  const sessions = listResult.status === 'fulfilled' && Array.isArray(listResult.value?.data)
    ? listResult.value.data.map(projectSession).filter(Boolean)
    : [];
  const latestSession = sessionResult.status === 'fulfilled' ? projectSession(sessionResult.value) : null;
  if (!latestSession && !sessions.length && agentResult.status === 'rejected') {
    throw agentResult.reason;
  }

  return {
    checkedAt: new Date().toISOString(),
    agent: agentResult.status === 'fulfilled' ? {
      id: asString(agentResult.value?.id, agentId),
      name: asString(agentResult.value?.name, 'Coordinator'),
      version: asNumber(agentResult.value?.version),
    } : null,
    latestSession,
    sessions: latestSession && !sessions.some((session) => session.id === latestSession.id)
      ? [latestSession, ...sessions]
      : sessions,
  };
}
