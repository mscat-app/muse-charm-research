// Copyright (c) Meta Platforms, Inc. and affiliates.
// Licensed under the Apache License, Version 2.0 (LICENSE-APACHE-2.0 at the top of the repository).
// Modified: ported from the Muse Gadgets SDK to JavaScript for this project (see THIRD_PARTY_NOTICES.md).
// Muse device API: leased VM lookup and device-token rotation, as
// linux/src/musegadget/muse_api.py and service.py do it.

import { apiRoot, fetchWithinOrigin } from "./net.js";

export const FETCH_PATH = "/fetch_vms";
export const REFRESH_PATH = "/device_token/refresh";
export const TOKEN_REFRESH_AGE_S = 3 * 3600; // service.py: rotate tokens older than this first
export const USER_AGENT = "muse-cloud-relay/0.1 (Cloudflare Workers)";

/** fetch_vms_with_status -> { vms, status } (status null for a transport failure). */
export async function fetchVms(accessToken, root, fetchImpl = fetch) {
  let resp;
  try {
    resp = await fetchWithinOrigin(root + FETCH_PATH, {
      method: "GET",
      headers: { Authorization: `Bearer ${accessToken}`, "X-API-Version": "1.0.0", "User-Agent": USER_AGENT },
    }, fetchImpl);
  } catch {
    return { vms: [], status: null };
  }
  if (resp.status < 200 || resp.status >= 300) return { vms: [], status: resp.status };
  let data;
  try { data = await resp.json(); } catch { return { vms: [], status: resp.status }; }
  if (!data || typeof data !== "object" || Array.isArray(data)) return { vms: [], status: resp.status };
  if (data.error_title || data.backend_error_code) return { vms: [], status: resp.status };
  if (!Array.isArray(data.vm_list)) return { vms: [], status: resp.status };
  const vms = [];
  for (const e of data.vm_list) {
    if (!e || typeof e !== "object") continue;
    const url = e.vm_ws_url || e.vm_url, token = e.vm_auth_token;
    if (url && token) vms.push({ vm_url: url, vm_auth_token: token, vm_name: e.vm_name || "", vm_id: e.vm_id || "", is_default: !!e.default });
  }
  return { vms, status: resp.status };
}

/** service.select_vm: the VM setup named, else the default, else the first. */
export function selectVm(vms, preferred) {
  if (typeof preferred === "string" && preferred) {
    const vm = vms.find((v) => (v.vm_id || v.vm_name) === preferred);
    if (vm) return vm;
  }
  return vms.find((v) => v.is_default) || vms[0] || null;
}

/**
 * refresh_device_token -> { tokens, status }. Presents only the refresh token
 * (as "Bearer hatch_refresh:<raw>"), never the access token.
 */
export async function refreshDeviceToken(refreshToken, deviceId, root, sdkToken, fetchImpl = fetch) {
  const raw = refreshToken.split(":").pop(); // rsplit(":", 1)[-1]
  const body = { device_id: deviceId };
  if (sdkToken) body.sdk_token = sdkToken;
  let resp;
  try {
    resp = await fetchWithinOrigin(root + REFRESH_PATH, {
      method: "POST",
      headers: { Authorization: `Bearer hatch_refresh:${raw}`, "Content-Type": "application/json", "User-Agent": USER_AGENT },
      body: JSON.stringify(body),
    }, fetchImpl);
  } catch {
    return { tokens: null, status: null };
  }
  if (resp.status < 200 || resp.status >= 300) return { tokens: null, status: resp.status };
  let data;
  try { data = await resp.json(); } catch { return { tokens: null, status: null }; }
  if (data && typeof data === "object" && data.payload && typeof data.payload === "object") data = data.payload;
  if (data && typeof data.access_token === "string" && data.access_token && typeof data.refresh_token === "string" && data.refresh_token) {
    return { tokens: { access_token: data.access_token, refresh_token: data.refresh_token }, status: 200 };
  }
  return { tokens: null, status: null };
}

export { apiRoot };
