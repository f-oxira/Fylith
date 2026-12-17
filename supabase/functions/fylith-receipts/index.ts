const MAX_BODY = 1_000_000;
const MAX_SKEW_SECONDS = 300;
const INSTANCE_STARTED_AT = Date.now();

function hexToBytes(value: string, expectedLength: number): Uint8Array | null {
  if (value.length !== expectedLength * 2 || !/^[0-9a-f]+$/i.test(value)) return null;
  const bytes = new Uint8Array(expectedLength);
  for (let i = 0; i < expectedLength; i += 1) {
    bytes[i] = Number.parseInt(value.slice(i * 2, i * 2 + 2), 16);
  }
  return bytes;
}

async function readBoundedBody(request: Request): Promise<Uint8Array | null> {
  const declaredLength = Number(request.headers.get("content-length") || 0);
  if (declaredLength > MAX_BODY) return null;
  if (!request.body) return new Uint8Array();

  const reader = request.body.getReader();
  const chunks: Uint8Array[] = [];
  let size = 0;
  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    size += value.byteLength;
    if (size > MAX_BODY) {
      await reader.cancel();
      return null;
    }
    chunks.push(value);
  }
  const body = new Uint8Array(size);
  let offset = 0;
  for (const chunk of chunks) {
    body.set(chunk, offset);
    offset += chunk.byteLength;
  }
  return body;
}

function jsonResponse(body: Record<string, unknown>, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json; charset=utf-8", "cache-control": "no-store" },
  });
}

function ephemeral(content: string): Record<string, unknown> {
  return { type: 4, data: { content, flags: 64 } };
}

function formatUptime(totalSeconds: number): string {
  const days = Math.floor(totalSeconds / 86_400);
  const hours = Math.floor((totalSeconds % 86_400) / 3_600);
  const minutes = Math.floor((totalSeconds % 3_600) / 60);
  const seconds = totalSeconds % 60;
  return `${days}d ${hours}h ${minutes}m ${seconds}s`;
}

function diagnosticResponse(stage: string, code?: string): Response {
  const detail = code ? `${stage} (${code})` : stage;
  return jsonResponse({
    accepted: true,
    response: ephemeral(`Staging diagnostic: ${detail}`),
  });
}

function sanitizedCode(value: unknown, fallback: string): string {
  return typeof value === "string" && /^[A-Z0-9_]{1,32}$/.test(value) ? value : fallback;
}

function trimTrailingSlashes(value: string): string {
  let end = value.length;
  while (end > 0 && value[end - 1] === "/") end -= 1;
  return value.slice(0, end);
}

async function callRpc(
  supabaseUrl: string,
  serviceRoleKey: string,
  functionName: string,
  args: Record<string, string>,
): Promise<{ ok: true; data: unknown } | { ok: false; code: string }> {
  const response = await fetch(
    `${trimTrailingSlashes(supabaseUrl)}/rest/v1/rpc/${functionName}`,
    {
      method: "POST",
      headers: {
        "content-type": "application/json",
        apikey: serviceRoleKey,
        authorization: `Bearer ${serviceRoleKey}`,
        "x-application-name": "fylith-discord-v10",
      },
      body: JSON.stringify(args),
    },
  );

  let result: unknown = null;
  try {
    result = await response.json();
  } catch {
    // Keep only the HTTP status for non-JSON PostgREST/proxy responses.
  }

  if (!response.ok) {
    const errorCode = result && typeof result === "object" && "code" in result
      ? (result as Record<string, unknown>).code
      : null;
    return { ok: false, code: sanitizedCode(errorCode, `HTTP_${response.status}`) };
  }
  return { ok: true, data: result };
}

Deno.serve(async (request: Request): Promise<Response> => {
  const handlerStartedAt = performance.now();
  let stage = "request";
  let signatureVerified = false;

  try {
    if (request.method !== "POST") return jsonResponse({ error: "Method not allowed." }, 405);

    stage = "discord_key_config";
    const publicKeyHex = Deno.env.get("DISCORD_PUBLIC_KEY") || "";
    const publicKey = hexToBytes(publicKeyHex, 32);
    if (!publicKey) {
      console.error("FYLITH_DIAG config_discord_public_key_missing_or_invalid");
      return jsonResponse({ error: "Signature verification is not configured." }, 503);
    }

    stage = "request_signature";
    const signature = hexToBytes(request.headers.get("x-signature-ed25519") || "", 64);
    const timestamp = request.headers.get("x-signature-timestamp") || "";
    if (!signature || !/^[0-9]{1,12}$/.test(timestamp)) {
      return jsonResponse({ error: "Invalid request signature." }, 401);
    }
    const timestampSeconds = Number(timestamp);
    if (!Number.isSafeInteger(timestampSeconds) || Math.abs(Date.now() / 1000 - timestampSeconds) > MAX_SKEW_SECONDS) {
      return jsonResponse({ error: "Invalid request signature." }, 401);
    }

    const body = await readBoundedBody(request);
    if (!body) return jsonResponse({ error: "Request too large." }, 413);
    const timestampBytes = new TextEncoder().encode(timestamp);
    const signedMessage = new Uint8Array(timestampBytes.length + body.length);
    signedMessage.set(timestampBytes);
    signedMessage.set(body, timestampBytes.length);

    const verifyKey = await crypto.subtle.importKey(
      "raw",
      publicKey,
      { name: "Ed25519" },
      false,
      ["verify"],
    );
    const validSignature = await crypto.subtle.verify(
      { name: "Ed25519" },
      verifyKey,
      signature,
      signedMessage,
    );
    if (!validSignature) return jsonResponse({ error: "Invalid request signature." }, 401);
    signatureVerified = true;

    stage = "interaction_payload";
    let payload: Record<string, unknown>;
    try {
      const parsed: unknown = JSON.parse(new TextDecoder("utf-8", { fatal: true }).decode(body));
      if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
        return jsonResponse({ error: "Invalid interaction." }, 400);
      }
      payload = parsed as Record<string, unknown>;
    } catch {
      return jsonResponse({ error: "Invalid JSON." }, 400);
    }

    // The Vercel adapter only delegates actual application commands. Never
    // persist a PING, component/modal body, or message/application content here.
    if (payload.type !== 2) return jsonResponse({ error: "Unsupported interaction." }, 400);
    const interactionId = payload.id;
    if (typeof interactionId !== "string" || !/^[0-9]{1,24}$/.test(interactionId)) {
      return jsonResponse({ error: "Invalid interaction ID." }, 400);
    }

    stage = "storage_config";
    const supabaseUrl = Deno.env.get("SUPABASE_URL");
    const serviceRoleKey = Deno.env.get("SUPABASE_SERVICE_ROLE_KEY");
    if (!supabaseUrl || !serviceRoleKey) {
      console.error("FYLITH_DIAG config_supabase_url_or_service_role_missing");
      return diagnosticResponse("config_supabase_url_or_service_role_missing");
    }

    stage = "claim_rpc";
    const claim = await callRpc(supabaseUrl, serviceRoleKey, "fylith_claim_interaction", {
      p_interaction_id: interactionId,
    });
    if (!claim.ok) {
      console.error("FYLITH_DIAG claim_rpc_failed", claim.code);
      return diagnosticResponse("claim_rpc_failed", claim.code);
    }
    if (claim.data !== true) return jsonResponse({ accepted: false, duplicate: true }, 409);

    const command = payload.data;
    const options = command && typeof command === "object"
      ? (command as Record<string, unknown>).options
      : undefined;
    const subcommand = Array.isArray(options) && options[0] && typeof options[0] === "object"
      ? (options[0] as Record<string, unknown>).name
      : undefined;
    const guildId = payload.guild_id;

    if (command && typeof command === "object" && (command as Record<string, unknown>).name === "fylith") {
      if (typeof guildId !== "string" || !/^[0-9]{1,24}$/.test(guildId)) {
        return jsonResponse({
          accepted: true,
          response: ephemeral("Use FyLith setup commands inside a server, not in direct messages."),
        });
      }

      if (subcommand === "status") {
        stage = "status_rpc";
        const statusRpcStartedAt = performance.now();
        const status = await callRpc(supabaseUrl, serviceRoleKey, "fylith_guild_is_setup", {
          p_guild_id: guildId,
        });
        const databaseLatencyMs = Math.max(0, Math.round(performance.now() - statusRpcStartedAt));
        if (!status.ok) {
          console.error("FYLITH_DIAG status_rpc_failed", status.code);
          return diagnosticResponse("status_rpc_failed", status.code);
        }
        if (typeof status.data !== "boolean") {
          console.error("FYLITH_DIAG status_rpc_invalid_response");
          return diagnosticResponse("status_rpc_invalid_response");
        }
        const handlerLatencyMs = Math.max(0, Math.round(performance.now() - handlerStartedAt));
        const instanceUptimeSeconds = Math.max(
          0,
          Math.floor((Date.now() - INSTANCE_STARTED_AT) / 1000),
        );
        const setupStatus = status.data ? "initialized" : "not initialized (run /fylith setup)";
        const content = [
          "Pong! FyLith interaction health check",
          "Supabase: online",
          `Server setup: ${setupStatus}`,
          `Database status-query latency: ${databaseLatencyMs} ms`,
          `Interaction handler time: ${handlerLatencyMs} ms`,
          `Function-instance uptime: ${formatUptime(instanceUptimeSeconds)}`,
          "Instance uptime is not total service uptime; serverless workers can restart at any time.",
        ].join(String.fromCharCode(10));
        return jsonResponse({ accepted: true, response: ephemeral(content) });
      }

      if (subcommand === "setup") {
        stage = "setup_permissions";
        const member = payload.member && typeof payload.member === "object"
          ? payload.member as Record<string, unknown>
          : {};
        const rawPermissions = member.permissions;
        let permissions = 0n;
        try {
          if (typeof rawPermissions !== "string" || !/^[0-9]{1,24}$/.test(rawPermissions)) throw new Error("invalid permissions");
          permissions = BigInt(rawPermissions);
        } catch {
          return jsonResponse({
            accepted: true,
            response: ephemeral("FyLith could not verify your server permissions; ask a manager to run setup."),
          });
        }
        const hasManageGuild = (permissions & 32n) !== 0n;
        const isAdministrator = (permissions & 8n) !== 0n;
        if (!hasManageGuild && !isAdministrator) {
          return jsonResponse({
            accepted: true,
            response: ephemeral("You need Manage Server or Administrator permission to initialize FyLith."),
          });
        }

        stage = "setup_rpc";
        const setup = await callRpc(supabaseUrl, serviceRoleKey, "fylith_setup_guild", {
          p_guild_id: guildId,
        });
        if (!setup.ok) {
          console.error("FYLITH_DIAG setup_rpc_failed", setup.code);
          return diagnosticResponse("setup_rpc_failed", setup.code);
        }
        return jsonResponse({
          accepted: true,
          response: ephemeral("FyLith has been initialized for this server. No channels, roles, or permissions were changed."),
        });
      }
    }

    return jsonResponse({ accepted: true });
  } catch (error) {
    const exceptionName = error instanceof Error && /^[A-Za-z0-9_]{1,40}$/.test(error.name)
      ? error.name
      : "unknown";
    console.error("FYLITH_DIAG unexpected_failure", stage, exceptionName);
    if (signatureVerified) return diagnosticResponse(`runtime_${stage}`, exceptionName);
    return jsonResponse({ error: "Internal server error." }, 500);
  }
});
