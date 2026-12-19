import axios from "axios";

const API_BASE = import.meta.env.VITE_API_URL || "http://localhost:8000";

// free-tier hosts sleep when idle and can take ~60 s to wake
const client = axios.create({ baseURL: API_BASE, timeout: 90000 });

// Start waking the backend as soon as the site opens (fire and forget).
if (typeof window !== "undefined") fetch(`${API_BASE}/api/health`, { mode: "no-cors" }).catch(() => {});

// A sleeping/restarting host answers 502/503/504 or nothing at all. Those requests never
// reached the app, so retrying is safe: up to 5 tries, ~10 s apart (~50 s of waking time).
client.interceptors.response.use(undefined, async (err) => {
  const cfg = err.config;
  const status = err.response?.status;
  const transient = !err.response || [502, 503, 504].includes(status);
  if (!cfg || !transient || (cfg._tries || 0) >= 4) return Promise.reject(err);
  cfg._tries = (cfg._tries || 0) + 1;
  await new Promise((r) => setTimeout(r, 10000));
  return client(cfg);
});

// Stable per-browser id: the fraud engine uses it to tell a customer's usual device from a new one.
function deviceId() {
  let id = localStorage.getItem("securix_device_id");
  if (!id) {
    id = (crypto.randomUUID ? crypto.randomUUID() : String(Math.random()).slice(2) + Date.now());
    localStorage.setItem("securix_device_id", id);
  }
  return id;
}

client.interceptors.request.use((config) => {
  config.headers["X-Device-Id"] = deviceId();
  const token = localStorage.getItem("securix_token");
  if (token) config.headers.Authorization = `Bearer ${token}`;
  return config;
});

export const api = {
  // ---- ScamShield
  scamStatus: () => client.get("/api/scamshield/status"),
  scamMessage: (text) => client.post("/api/scamshield/analyze-message", { text }),
  scamAnalyze: (p) => client.post("/api/scamshield/analyze", p),
  scamReport: (p) => client.post("/api/scamshield/report", p),
  scamFlagged: (params) => client.get("/api/scamshield/admin/flagged", { params }),
  scamCheck: (id) => client.get(`/api/scamshield/admin/checks/${id}`),
  scamDecide: (id, decision, note) => client.post(`/api/scamshield/admin/checks/${id}/decision`, { decision, note }),

  // ---- Fraud Network Intelligence
  netSummary: () => client.get("/api/network-intel/summary", { params: { min_score: 35 } }),
  netGraph: (params) => client.get("/api/network-intel/graph", { params }),
  netNode: (id) => client.get(`/api/network-intel/nodes/${encodeURIComponent(id)}`),
  netDemo: () => client.post("/api/network-intel/demo-data"),

  // ---- demo bank (simulated money)
  bankOverview: () => client.get("/api/bank/overview"),
  bankOpen: () => client.post("/api/bank/open-account"),
  bankStatement: (q) => client.get("/api/bank/statement", { params: q ? { q } : {} }),
  bankStatementCsv: () => client.get("/api/bank/statement.csv", { responseType: "blob" }),
  bankPayees: () => client.get("/api/bank/payees"),
  bankAddPayee: (p) => client.post("/api/bank/payees", p),
  bankRemovePayee: (id) => client.delete(`/api/bank/payees/${id}`),
  bankPay: (p) => client.post("/api/bank/payments", p),
  bankPayments: () => client.get("/api/bank/payments"),
  bankConfirm: (ref, current_password) => client.post(`/api/bank/payments/${ref}/confirm`, { current_password }),
  bankCancel: (ref, not_me = false) => client.post(`/api/bank/payments/${ref}/cancel`, { not_me }),
  bankCards: () => client.get("/api/bank/cards"),
  bankCardAction: (id, action) => client.post(`/api/bank/cards/${id}`, { action }),
  bankScenarios: () => client.get("/api/bank/demo/scenarios"),
  bankRunScenario: (key) => client.post(`/api/bank/demo/scenarios/${key}`),
  bankReset: () => client.post("/api/bank/demo/reset"),

  register: (payload) => client.post("/api/auth/register", payload),
  login: (email, password) => {
    const form = new URLSearchParams();
    form.append("username", email);
    form.append("password", password);
    return client.post("/api/auth/login", form, {
      headers: { "Content-Type": "application/x-www-form-urlencoded" },
    });
  },
  me: () => client.get("/api/auth/me"),

  uploadDocument: (documentType, file, phoneNumber) => {
    const form = new FormData();
    form.append("document_type", documentType);
    form.append("file", file);
    if (phoneNumber) form.append("phone_number", phoneNumber);
    return client.post("/api/kyc/document", form);
  },
  verifyFace: (verificationId, frameBlobs) => {
    const form = new FormData();
    frameBlobs.forEach((blob, i) => form.append("frames", blob, `frame_${i}.jpg`));
    return client.post(`/api/kyc/face/${verificationId}`, form);
  },
  finalize: (verificationId) => client.post(`/api/kyc/finalize/${verificationId}`),
  mine: () => client.get("/api/kyc/mine"),
  getVerification: (id) => client.get(`/api/kyc/${id}`),
  getFullReport: (id) => client.get(`/api/kyc/${id}/full-report`),

  // Aadhaar Secure QR module (additional)
  getAadhaarQr: (id) => client.get(`/api/kyc/${id}/aadhaar-qr`),

  // Risk-based step-up flow (additional)
  getStepUp: (id) => client.get(`/api/kyc/${id}/step-up`),
  requestStepUpOtp: (id) => client.post(`/api/kyc/${id}/step-up/otp/request`),
  verifyStepUpOtp: (id, otp) => client.post(`/api/kyc/${id}/step-up/otp/verify`, { otp }),
  submitStepUpSelfie: (id, frameBlobs) => {
    const form = new FormData();
    frameBlobs.forEach((blob, i) => form.append("frames", blob, `frame_${i}.jpg`));
    return client.post(`/api/kyc/${id}/step-up/selfie`, form);
  },
  requestVideoKyc: (id) => client.post(`/api/kyc/${id}/step-up/video-kyc/request`),

  // Module 2 - device fingerprint + geo-velocity
  sendDeviceSignal: (verificationId, deviceFingerprint, phoneNumber) =>
    client.post(`/api/kyc/${verificationId}/device-signal`, {
      device_fingerprint: deviceFingerprint,
      phone_number: phoneNumber || null,
    }),

  // Module 1 - challenge-response liveness
  getChallenge: (verificationId) => client.get(`/api/kyc/${verificationId}/challenge`),
  submitChallenge: (verificationId, challengeType, framesBase64) =>
    client.post(`/api/kyc/${verificationId}/challenge`, {
      challenge_type: challengeType,
      frames_base64: framesBase64,
    }),

  // Module 3 - fraud network (admin only)
  getFraudNetwork: (verificationId) => client.get(`/api/fraud/${verificationId}/network`),

  adminStats: () => client.get("/api/admin/stats"),
  adminVerifications: (status) =>
    client.get("/api/admin/verifications", { params: status ? { status } : {} }),
  adminDecision: (id, status, admin_note) =>
    client.post(`/api/admin/verifications/${id}/decision`, { status, admin_note }),
  adminAuditLogs: (limit = 50) => client.get("/api/admin/audit-logs", { params: { limit } }),
  adminUsers: () => client.get("/api/admin/users"),

  // Manual review queue (additional module)
  listReviews: (status) => client.get("/api/reviews", { params: status ? { status } : {} }),
  createReview: (verificationId, reason, priority = "medium") =>
    client.post("/api/reviews", { verification_id: verificationId, reason, priority }),
  updateReview: (reviewId, payload) => client.patch(`/api/reviews/${reviewId}`, payload),

  // Video-KYC queue (additional module - risk-based step-up flow, admin side)
  listVideoKycQueue: (status) => client.get("/api/admin/video-kyc", { params: status ? { status } : {} }),
  assignVideoKyc: (entryId, agentId) => client.post(`/api/admin/video-kyc/${entryId}/assign`, { agent_id: agentId || null }),
  completeVideoKyc: (entryId, decision, notes) => client.post(`/api/admin/video-kyc/${entryId}/complete`, { decision, notes }),
  cancelVideoKyc: (entryId) => client.post(`/api/admin/video-kyc/${entryId}/cancel`),

  // KYC-as-a-service: API keys + webhooks (admin only)
  createApiKey: (name) => client.post("/api/integrations/api-keys", { name }),
  listApiKeys: () => client.get("/api/integrations/api-keys"),
  revokeApiKey: (id) => client.delete(`/api/integrations/api-keys/${id}`),
  createWebhook: (apiKeyId, url) => client.post("/api/integrations/webhooks", { api_key_id: apiKeyId, url }),
  listWebhooks: () => client.get("/api/integrations/webhooks"),
  revokeWebhook: (id) => client.delete(`/api/integrations/webhooks/${id}`),
  webhookDeliveries: (id) => client.get(`/api/integrations/webhooks/${id}/deliveries`),

  // ---- SECURIX Security Centre (customer) ----
  scOverview: () => client.get("/api/security-centre/overview"),
  scDevices: () => client.get("/api/security-centre/devices"),
  scTrustDevice: (id, current_password) => client.post(`/api/security-centre/devices/${id}/trust`, { current_password }),
  scRemoveDevice: (id, current_password) => client.delete(`/api/security-centre/devices/${id}`, { data: { current_password } }),
  scLoginActivity: () => client.get("/api/security-centre/login-activity"),
  scAlerts: () => client.get("/api/security-centre/alerts"),
  scRespondAlert: (id, response) => client.post(`/api/security-centre/alerts/${id}/respond`, { response }),
  scBeneficiaryWarnings: () => client.get("/api/security-centre/beneficiary-warnings"),
  scRecentPayments: () => client.get("/api/security-centre/recent-payments"),
  scTriage: (description, amount) => client.post("/api/security-centre/reports/triage", { description, amount: amount || null }),
  scReport: (payload) => client.post("/api/security-centre/reports", payload),
  scReports: () => client.get("/api/security-centre/reports"),
  scProtect: (payload) => client.post("/api/security-centre/protection-requests", payload),
  scProtections: () => client.get("/api/security-centre/protection-requests"),

  // ---- Fraud Intelligence (staff) ----
  fiOverview: (days = 30) => client.get("/api/fraud-intel/overview", { params: { days } }),
  fiTransactions: (params) => client.get("/api/fraud-intel/transactions", { params }),
  fiTransaction: (ref) => client.get(`/api/fraud-intel/transactions/${encodeURIComponent(ref)}`),
  fiAlerts: (params) => client.get("/api/fraud-intel/alerts", { params }),
  fiCustomerRisk: (ref) => client.get(`/api/fraud-intel/customers/${encodeURIComponent(ref)}/risk`),
  fiMuleClusters: () => client.get("/api/fraud-intel/mules/clusters"),
  fiMuleGraph: (params) => client.get("/api/fraud-intel/mules/graph", { params }),
  fiKycList: (params) => client.get("/api/fraud-intel/kyc", { params }),
  fiKyc: (id, params) => client.get(`/api/fraud-intel/kyc/${id}`, { params }),
  fiKycImage: (id, kind) => client.get(`/api/fraud-intel/kyc/${id}/image/${kind}`, { responseType: "blob" }),
  casesList: (params) => client.get("/api/cases", { params }),
  casesAssignees: () => client.get("/api/cases/assignees"),
  caseGet: (id) => client.get(`/api/cases/${id}`),
  caseCreate: (payload) => client.post("/api/cases", payload),
  caseAssign: (id, assignee_id) => client.post(`/api/cases/${id}/assign`, { assignee_id }),
  caseNote: (id, text) => client.post(`/api/cases/${id}/notes`, { text }),
  caseEvidence: (id, payload) => client.post(`/api/cases/${id}/evidence`, payload),
  caseStatus: (id, status, note) => client.post(`/api/cases/${id}/status`, { status, note }),
  caseDecision: (id, decision, rationale) => client.post(`/api/cases/${id}/decision`, { decision, rationale }),
  auditLog: (params) => client.get("/api/compliance/audit", { params }),
  auditVerify: () => client.get("/api/compliance/audit/verify"),
  decisionsLog: () => client.get("/api/compliance/decisions"),
  staffList: () => client.get("/api/admin/staff"),
  staffCreate: (payload) => client.post("/api/admin/staff", payload),
  simStatus: () => client.get("/api/simulation/status"),
  simSeed: (payload) => client.post("/api/simulation/seed", payload),
  simWipe: () => client.delete("/api/simulation/data"),
  simLink: (email) => client.post("/api/simulation/link-user", { email }),
  simBankConfirm: (reference, outcome) => client.post(`/api/simulation/bank-confirm/${reference}`, { outcome }),

  // Status notifications log (admin only)
  notificationLog: () => client.get("/api/integrations/notifications"),
};

export default client;
