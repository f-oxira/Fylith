import { createClient } from "https://esm.sh/@supabase/supabase-js@2.49.1";
import nacl from "https://esm.sh/tweetnacl@1.0.3";

const MAX_BODY = 1_000_000;
const MAX_SKEW_SECONDS = 300;
const DISCORD_API_VERSION = 10;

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

Deno.serve(async (request: Request): Promise<Response> => {
  if (request.method !== "POST") return jsonResponse({ error: "Method not allowed." }, 405);

  const publicKeyHex = Deno.env.get("DISCORD_PUBLIC_KEY") || "";
  const publicKey = hexToBytes(publicKeyHex, 32);
  if (!publicKey) return jsonResponse({ error: "Signature verification is not configured." }, 503);

  const signature = hexToBytes(request.headers.get("x-signature-ed25519") || "", 64);
  const timestamp = request.headers.get("x-signature-timestamp") || "";
  if (!signature || !/^\d{1,12}$/.test(timestamp)) {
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
  if (!nacl.sign.detached.verify(signedMessage, signature, publicKey)) {
    return jsonResponse({ error: "Invalid request signature." }, 401);
  }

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
  if (typeof interactionId !== "string" || !/^\d{1,24}$/.test(interactionId)) {
    return jsonResponse({ error: "Invalid interaction ID." }, 400);
  }

  const supabaseUrl = Deno.env.get("SUPABASE_URL");
  const serviceRoleKey = Deno.env.get("SUPABASE_SERVICE_ROLE_KEY");
  if (!supabaseUrl || !serviceRoleKey) {
    return jsonResponse({ error: "Storage is not configured." }, 503);
  }

  const client = createClient(supabaseUrl, serviceRoleKey, {
    auth: { persistSession: false, autoRefreshToken: false },
    global: { headers: { "x-application-name": `fylith-discord-v${DISCORD_API_VERSION}` } },
  });
  const { data, error } = await client.rpc("fylith_claim_interaction", {
    p_interaction_id: interactionId,
  });
  if (error) {
    // Do not log request bodies, signatures, IDs, or database response details.
    console.error("Fylith interaction receipt storage failed.");
    return jsonResponse({ error: "Storage is temporarily unavailable." }, 503);
  }
  if (data !== true) return jsonResponse({ accepted: false, duplicate: true }, 409);

  const command = payload.data;
  const options = command && typeof command === "object"
    ? (command as Record<string, unknown>).options
    : undefined;
  const subcommand = Array.isArray(options) && options[0] && typeof options[0] === "object"
    ? (options[0] as Record<string, unknown>).name
    : undefined;
  const guildId = payload.guild_id;
  const ephemeral = (content: string) => ({
    type: 4,
    data: { content, flags: 64 },
  });

  if (command && typeof command === "object" && (command as Record<string, unknown>).name === "fylith") {
    if (typeof guildId !== "string" || !/^\d{1,24}$/.test(guildId)) {
      return jsonResponse({
        accepted: true,
        response: ephemeral("Use FyLith setup commands inside a server, not in direct messages."),
      });
    }

    if (subcommand === "status") {
      const { data: configured, error: statusError } = await client.rpc("fylith_guild_is_setup", {
        p_guild_id: guildId,
      });
      if (statusError) {
        console.error("FyLith guild setup status lookup failed.");
        return jsonResponse({ error: "Storage is temporarily unavailable." }, 503);
      }
      const content = configured === true
        ? "FyLith has been initialized for this server. The broader feature migration is still in progress."
        : "FyLith has not been initialized here. A server manager can run /fylith setup. The broader feature migration is still in progress.";
      return jsonResponse({ accepted: true, response: ephemeral(content) });
    }

    if (subcommand === "setup") {
      const member = payload.member && typeof payload.member === "object"
        ? payload.member as Record<string, unknown>
        : {};
      const rawPermissions = member.permissions;
      let permissions = 0n;
      try {
        if (typeof rawPermissions !== "string" || !/^\d{1,24}$/.test(rawPermissions)) throw new Error("invalid permissions");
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
      const { error: setupError } = await client.rpc("fylith_setup_guild", {
        p_guild_id: guildId,
      });
      if (setupError) {
        console.error("FyLith guild setup write failed.");
        return jsonResponse({ error: "Storage is temporarily unavailable." }, 503);
      }
      return jsonResponse({
        accepted: true,
        response: ephemeral("FyLith has been initialized for this server. No channels, roles, or permissions were changed."),
      });
    }
  }

  return jsonResponse({ accepted: true });
});
