const MAX_BODY = 1e6;
const MAX_SKEW_SECONDS = 300;
const INSTANCE_STARTED_AT = Date.now();
function hexToBytes(value, expectedLength) {
  if (value.length !== expectedLength * 2 || !/^[0-9a-f]+$/i.test(value)) return null;
  const bytes = new Uint8Array(expectedLength);
  for (let i = 0; i < expectedLength; i += 1) {
    bytes[i] = Number.parseInt(value.slice(i * 2, i * 2 + 2), 16);
  }
  return bytes;
}
async function readBoundedBody(request) {
  const declaredLength = Number(request.headers.get("content-length") || 0);
  if (declaredLength > MAX_BODY) return null;
  if (!request.body) return new Uint8Array();
  const reader = request.body.getReader();
  const chunks = [];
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
function jsonResponse(body, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json; charset=utf-8", "cache-control": "no-store" }
  });
}
function ephemeral(content) {
  return { type: 4, data: { content, flags: 64, allowed_mentions: { parse: [] } } };
}
function formatUptime(totalSeconds) {
  const days = Math.floor(totalSeconds / 86400);
  const hours = Math.floor(totalSeconds % 86400 / 3600);
  const minutes = Math.floor(totalSeconds % 3600 / 60);
  const seconds = totalSeconds % 60;
  return `${days}d ${hours}h ${minutes}m ${seconds}s`;
}
function snowflakeList(value) {
  if (!Array.isArray(value)) return [];
  return value.filter(
    (item) => (typeof item === "string" || typeof item === "number") && /^[0-9]{1,24}$/.test(String(item))
  ).map(String);
}
function nestedRecord(root, key) {
  const value = root[key];
  return value && typeof value === "object" && !Array.isArray(value) ? value : {};
}
function canManageExactConfig(member, config) {
  const memberRoles = new Set(snowflakeList(member.roles));
  const configuredRoles = new Set(snowflakeList(nestedRecord(config, "roles").manager_role_ids));
  if ([...memberRoles].some((roleId) => configuredRoles.has(roleId))) return true;
  try {
    if (typeof member.permissions === "string" && /^[0-9]{1,24}$/.test(member.permissions)) {
      return (BigInt(member.permissions) & 8n) !== 0n;
    }
  } catch {
    return false;
  }
  return false;
}
function configEmbed(guildId, config) {
  const roles = nestedRecord(config, "roles");
  const channels = nestedRecord(config, "channels");
  const tickets = nestedRecord(config, "tickets");
  const stafflist = nestedRecord(config, "stafflist");
  const giveaways = nestedRecord(config, "giveaways");
  const blacklists = nestedRecord(config, "blacklists");
  const logs = nestedRecord(config, "logs");
  const logEnabled = nestedRecord(logs, "enabled");
  const logEventKeys = [
    "ticket_created",
    "ticket_closed",
    "transcript_generated",
    "transcript_delivered",
    "giveaway_created",
    "giveaway_completed",
    "giveaway_rerolled",
    "winner_ticket_created",
    "blacklist_added",
    "blacklist_removed",
    "config_changed",
    "permission_changed"
  ];
  const roleRefs = (key) => {
    const ids = snowflakeList(roles[key]);
    return ids.length ? ids.slice(0, 4).map((id) => `<@&${id}>`).join(", ") + (ids.length > 4 ? `, +${ids.length - 4} more` : "") : "\u2014";
  };
  const channelRef = (key, section) => {
    const source = section === "logs" ? logs : section === "blacklists" ? blacklists : channels;
    const value = source[key] ?? channels[key] ?? logs[key] ?? blacklists[key];
    const id = typeof value === "string" || typeof value === "number" ? String(value) : "";
    return /^[0-9]{1,24}$/.test(id) ? `<#${id}>` : "\u2014";
  };
  const channelRefs = (key) => {
    const ids = snowflakeList(channels[key]);
    return ids.length ? ids.slice(0, 4).map((id) => `<#${id}>`).join(", ") + (ids.length > 4 ? `, +${ids.length - 4} more` : "") : "\u2014";
  };
  const scalar = (value, fallback, maxLength = 100) => {
    if (typeof value !== "boolean" && typeof value !== "number" && typeof value !== "string") return fallback;
    return String(value).slice(0, maxLength);
  };
  const stafflistRoleId = typeof stafflist.starting_role_id === "string" && /^[0-9]{1,24}$/.test(stafflist.starting_role_id) ? `<@&${stafflist.starting_role_id}>` : "\u2014";
  const fields = [
    { name: "\u{1F3AB} Ticket settings", value: `Max per user: ${scalar(tickets.max_tickets_per_user, "1")}
Name format: \`${scalar(tickets.ticket_name_format, "{user_name}")}\`
Auto transcript: ${scalar(tickets.auto_transcript, "true")} \xB7 DM: ${scalar(tickets.auto_transcript_dm, "true")}
Delete on close: ${scalar(tickets.delete_on_close, "false")}
Staff pings: team ${scalar(tickets.ping_staff_team, "true")} \xB7 high staff ${scalar(tickets.ping_high_staff, "true")} \xB7 report manager ${scalar(tickets.ping_manager_on_report, "true")}
Ticket notification roles: /ticket ping list
Panel questions: support ${tickets.panel_message_general ? "customized" : "default"} \xB7 staff report ${tickets.panel_message_staff ? "customized" : "default"}; edit with /ticket question-set/list/remove`, inline: false },
    { name: "\u{1FAAA} Staff-list settings", value: `Role-based list starting role: ${stafflistRoleId}
Use /stafflist config to change this role.`, inline: false },
    { name: "\u{1F381} Giveaway settings", value: `Default duration: ${scalar(giveaways.default_duration_seconds, "86400")}s
Default winners: ${scalar(giveaways.default_winner_count, "1")}
Auto winner tickets: ${scalar(giveaways.auto_winner_tickets, "true")}
Winner notify: ${scalar(giveaways.winner_notify, "true")} \xB7 Host notify: ${scalar(giveaways.host_notify, "true")}
Entry requirement: ${scalar(giveaways.entry_requirement, "None", 300)}`, inline: false },
    { name: "\u{1F465} Roles", value: `Staff Team: ${roleRefs("staff_team_role_ids")}
High Staff: ${roleRefs("high_staff_role_ids")}
Manager+: ${roleRefs("manager_role_ids")}
Ticket Manager: ${roleRefs("ticket_manager_role_ids")}
Ticket Closing: ${roleRefs("ticket_close_role_ids")}
Staff report access: ${roleRefs("staff_report_access_role_ids")}`, inline: false },
    { name: "\u{1F381} Giveaway roles", value: `Creators: ${roleRefs("giveaway_creator_role_ids")}
Managers: ${roleRefs("giveaway_manager_role_ids")}
Reroll: ${roleRefs("giveaway_reroll_role_ids")}
End: ${roleRefs("giveaway_end_role_ids")}`, inline: false },
    { name: "\u{1F6AB} Blacklist access", value: `Ticket and giveaway blacklist commands require High Staff+ (including higher roles), Discord administrator, owner or operator.
Reason mandatory: ${scalar(blacklists.reason_mandatory, "true")}
Action logging: ${scalar(blacklists.log_actions, "true")} \xB7 channel: ${channelRef("log_channel_id", "blacklists")}`, inline: false },
    { name: "\u{1F4AC} Channels", value: `General panel: ${channelRef("general_panel_channel_id")}
Staff panel: ${channelRef("staff_panel_channel_id")}
Transcript: ${channelRef("transcript_channel_id")}
Ticket close log: ${channelRef("ticket_log_channel_id")}
Ticket create log: ${channelRef("ticket_created_log_channel_id")}
GW announcement: ${channelRef("giveaway_announcement_channel_id")}
GW log: ${channelRef("giveaway_log_channel_id")}
Winner ticket log: ${channelRef("winner_ticket_log_channel_id")}
Winner category: ${channelRef("winner_ticket_category_id")}
General category: ${channelRef("general_ticket_category_id")}
Staff report category: ${channelRef("staff_report_category_id")}`, inline: false },
    { name: "\u{1F4AC} Additional channels", value: `Reopened ticket category: ${channelRef("reopen_ticket_category_id")}
Ticket move categories: ${channelRefs("ticket_move_category_ids")}
Handover categories: ${channelRefs("handover_category_ids")}
Public suggestions: ${channelRef("suggestions_channel_id")}
Staff suggestion review: ${channelRef("suggestions_review_channel_id")}`, inline: false },
    { name: "\u{1F4CB} Logging", value: `Log channel: ${channelRef("channel_id")}
Enabled events: ${logEventKeys.filter((key) => typeof logEnabled[key] === "boolean" ? logEnabled[key] : true).length}/${logEventKeys.length}`, inline: false }
  ];
  return {
    title: "\u{1F441}\uFE0F Current Configuration",
    description: `Guild: ${guildId}`,
    color: 5793266,
    fields
  };
}
function configPermissionsEmbed(guildId, config) {
  const roles = nestedRecord(config, "roles");
  const managerIds = snowflakeList(roles.manager_role_ids);
  const highStaffIds = snowflakeList(roles.high_staff_role_ids);
  const roleMentions = (ids) => ids.length ? ids.slice(0, 8).map((id) => `<@&${id}>`).join(", ")
    + (ids.length > 8 ? `, +${ids.length - 8} more` : "") : "No roles configured";
  return {
    title: "Configuration permissions",
    description: `Guild: ${guildId}. Command-specific checks still apply, and Discord channel permissions may further restrict access.`,
    color: 5793266,
    fields: [
      { name: "Exact configuration access", value: `Configured Manager roles: ${roleMentions(managerIds)}\nAlso allowed: server owner and Discord Administrator. Higher roles alone do not inherit access to /config, /config reset, or Manager-role editing.`, inline: false },
      { name: "Manager+ commands", value: managerIds.length
        ? `Configured Manager roles and roles ranked above the lowest configured Manager role, plus owner and Discord Administrator.`
        : `Only owner and Discord Administrator qualify; no Manager role is configured, so no hierarchy is inferred.`, inline: false },
      { name: "High Staff+ commands", value: highStaffIds.length
        ? `Configured High Staff roles and roles ranked above the lowest configured High Staff role; Manager+, owner, and Discord Administrator also qualify.`
        : `Manager+, owner, and Discord Administrator qualify. No High Staff hierarchy is inferred without a configured High Staff role.`, inline: false },
      { name: "Blacklist commands", value: `High Staff+ and configured bot operators may use the ticket and giveaway blacklist commands. Operator status alone does not grant /config access.`, inline: false },
      { name: "Configured roles", value: `High Staff: ${roleMentions(highStaffIds)}\nManager+: ${roleMentions(managerIds)}\nStaff Team: ${roleMentions(snowflakeList(roles.staff_team_role_ids))}`, inline: false }
    ]
  };
}
async function discordApiJson(path, token, init = {}) {
  try {
    const response = await fetch(`https://discord.com/api/v10${path}`, {
      ...init,
      headers: { authorization: `Bot ${token}`, "content-type": "application/json", ...init.headers || {} },
      signal: AbortSignal.timeout(4e3)
    });
    if (!response.ok) return null;
    const value = await response.json();
    return value && typeof value === "object" && !Array.isArray(value) ? value : null;
  } catch {
    return null;
  }
}
function findOption(options, name) {
  if (!Array.isArray(options)) return null;
  const found = options.find((item) => item && typeof item === "object" && item.name === name);
  return found && typeof found === "object" ? found : null;
}
function optionSnowflake(options, name) {
  const option = findOption(options, name);
  const value = option?.value;
  return (typeof value === "string" || typeof value === "number") && /^[0-9]{1,24}$/.test(String(value)) ? String(value) : null;
}
function parsePermission(value) {
  return typeof value === "string" && /^[0-9]{1,24}$/.test(value) ? BigInt(value) : 0n;
}
function roleChannelPermissions(guildId, role, overwrites) {
  let permissions = parsePermission(role.permissions);
  if ((permissions & 8n) !== 0n) return (1n << 53n) - 1n;
  const records = overwrites.filter((entry) => !!entry && typeof entry === "object" && !Array.isArray(entry));
  const apply = (entry) => {
    permissions = permissions & ~parsePermission(entry.deny) | parsePermission(entry.allow);
  };
  const everyone = records.find((entry) => entry.type === 0 && entry.id === guildId);
  if (everyone) apply(everyone);
  if (typeof role.id === "string" && role.id !== guildId) {
    const own = records.find((entry) => entry.type === 0 && entry.id === role.id);
    if (own) apply(own);
  }
  return permissions;
}
function channelPermissions(guildId, userId, memberRoleIds, roles, overwrites, isOwner) {
  const roleMap = /* @__PURE__ */ new Map();
  for (const role of roles) {
    if (role && typeof role === "object") {
      const record = role;
      if (typeof record.id === "string") roleMap.set(record.id, record);
    }
  }
  const ids = /* @__PURE__ */ new Set([guildId, ...memberRoleIds]);
  let permissions = 0n;
  for (const id of ids) permissions |= parsePermission(roleMap.get(id)?.permissions);
  const administrator = (permissions & 8n) !== 0n;
  if (isOwner || administrator) return (1n << 53n) - 1n;
  const applyOverwrite = (deny, allow) => {
    permissions = permissions & ~deny | allow;
  };
  const overwriteRecords = overwrites.filter((entry) => !!entry && typeof entry === "object" && !Array.isArray(entry));
  const everyoneOverwrite = overwriteRecords.find((entry) => entry.type === 0 && entry.id === guildId);
  if (everyoneOverwrite) applyOverwrite(parsePermission(everyoneOverwrite.deny), parsePermission(everyoneOverwrite.allow));
  let roleDeny = 0n;
  let roleAllow = 0n;
  for (const entry of overwriteRecords) {
    if (entry.type === 0 && typeof entry.id === "string" && entry.id !== guildId && ids.has(entry.id)) {
      roleDeny |= parsePermission(entry.deny);
      roleAllow |= parsePermission(entry.allow);
    }
  }
  if (roleDeny || roleAllow) applyOverwrite(roleDeny, roleAllow);
  const memberOverwrite = overwriteRecords.find((entry) => entry.type === 1 && entry.id === userId);
  if (memberOverwrite) applyOverwrite(parsePermission(memberOverwrite.deny), parsePermission(memberOverwrite.allow));
  return permissions;
}
async function canManageManagerPlus(guildId, actorId, member, config, isOwner, roles) {
  if (isOwner) return true;
  let permissions = 0n;
  try {
    if (typeof member.permissions === "string" && /^[0-9]{1,24}$/.test(member.permissions)) {
      permissions = BigInt(member.permissions);
    }
  } catch {
    permissions = 0n;
  }
  if ((permissions & 8n) !== 0n) return true;
  const memberRoleIds = new Set(snowflakeList(member.roles));
  const managerRoleIds = snowflakeList(nestedRecord(config, "roles").manager_role_ids);
  if (managerRoleIds.some((id) => memberRoleIds.has(id))) return true;
  const roleRecords = roles.filter((role) => !!role && typeof role === "object" && !Array.isArray(role));
  const configuredPositions = roleRecords.filter((role) => typeof role.id === "string" && managerRoleIds.includes(role.id)).map((role) => typeof role.position === "number" ? role.position : -1).filter((position) => position >= 0);
  if (!configuredPositions.length) return false;
  const threshold = Math.min(...configuredPositions);
  return roleRecords.some((role) => typeof role.id === "string" && memberRoleIds.has(role.id) && typeof role.position === "number" && role.position > threshold);
}
async function discordApiList(path, token) {
  try {
    const response = await fetch(`https://discord.com/api/v10${path}`, {
      headers: { authorization: `Bot ${token}` },
      signal: AbortSignal.timeout(4e3)
    });
    if (!response.ok) return null;
    const value = await response.json();
    return Array.isArray(value) ? value : null;
  } catch {
    return null;
  }
}
async function canManageHighStaffPlus(guildId, actorId, member, config, isOwner, roles) {
  if (await canManageManagerPlus(guildId, actorId, member, config, isOwner, roles)) return true;
  const operatorIds = (Deno.env.get("BOT_OPERATOR_IDS") || "").split(",").map((id) => id.trim());
  if (operatorIds.includes(actorId)) return true;
  const memberRoleIds = new Set(snowflakeList(member.roles));
  const highRoleIds = snowflakeList(nestedRecord(config, "roles").high_staff_role_ids);
  if (highRoleIds.some((id) => memberRoleIds.has(id))) return true;
  const roleRecords = roles.filter((role) => !!role && typeof role === "object" && !Array.isArray(role));
  const positions = roleRecords.filter((role) => typeof role.id === "string" && highRoleIds.includes(role.id)).map((role) => typeof role.position === "number" ? role.position : -1).filter((position) => position >= 0);
  if (!positions.length) return false;
  const threshold = Math.min(...positions);
  return roleRecords.some((role) => typeof role.id === "string" && memberRoleIds.has(role.id) && typeof role.position === "number" && role.position > threshold);
}
async function isGuildOwner(guildId, actorId) {
  const botToken = Deno.env.get("DISCORD_BOT_TOKEN") || "";
  if (!botToken || !/^[0-9]{1,24}$/.test(guildId) || !/^[0-9]{1,24}$/.test(actorId)) return false;
  try {
    const response = await fetch(`https://discord.com/api/v10/guilds/${guildId}`, {
      headers: { authorization: `Bot ${botToken}` },
      signal: AbortSignal.timeout(4e3)
    });
    if (!response.ok) return false;
    const guild = await response.json();
    return typeof guild.owner_id === "string" && guild.owner_id === actorId;
  } catch {
    return false;
  }
}
function diagnosticResponse(stage, code) {
  const detail = code ? `${stage} (${code})` : stage;
  return jsonResponse({
    accepted: true,
    response: ephemeral(`Staging diagnostic: ${detail}`)
  });
}
function sanitizedCode(value, fallback) {
  return typeof value === "string" && /^[A-Z0-9_]{1,32}$/.test(value) ? value : fallback;
}
function trimTrailingSlashes(value) {
  let end = value.length;
  while (end > 0 && value[end - 1] === "/") end -= 1;
  return value.slice(0, end);
}
async function callRpc(supabaseUrl, serviceRoleKey, functionName, args) {
  const response = await fetch(
    `${trimTrailingSlashes(supabaseUrl)}/rest/v1/rpc/${functionName}`,
    {
      method: "POST",
      headers: {
        "content-type": "application/json",
        apikey: serviceRoleKey,
        authorization: `Bearer ${serviceRoleKey}`,
        "x-application-name": "fylith-discord-v10"
      },
      body: JSON.stringify(args)
    }
  );
  let result = null;
  try {
    result = await response.json();
  } catch {
  }
  if (!response.ok) {
    const errorCode = result && typeof result === "object" && "code" in result ? result.code : null;
    return { ok: false, code: sanitizedCode(errorCode, `HTTP_${response.status}`) };
  }
  return { ok: true, data: result };
}
Deno.serve(async (request) => {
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
    if (!Number.isSafeInteger(timestampSeconds) || Math.abs(Date.now() / 1e3 - timestampSeconds) > MAX_SKEW_SECONDS) {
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
      ["verify"]
    );
    const validSignature = await crypto.subtle.verify(
      { name: "Ed25519" },
      verifyKey,
      signature,
      signedMessage
    );
    if (!validSignature) return jsonResponse({ error: "Invalid request signature." }, 401);
    signatureVerified = true;
    stage = "interaction_payload";
    let payload;
    try {
      const parsed = JSON.parse(new TextDecoder("utf-8", { fatal: true }).decode(body));
      if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
        return jsonResponse({ error: "Invalid interaction." }, 400);
      }
      payload = parsed;
    } catch {
      return jsonResponse({ error: "Invalid JSON." }, 400);
    }
    if (payload.type !== 2 && payload.type !== 5) return jsonResponse({ error: "Unsupported interaction." }, 400);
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
    if (payload.type === 5) {
      const modal = payload.data && typeof payload.data === "object" ? payload.data : {};
      const customId = modal.custom_id;
      const match = typeof customId === "string" ? /^config-reset:([0-9]{1,24}):(all|tickets|giveaways|roles|channels|logs|blacklists)$/.exec(customId) : null;
      const guildId2 = payload.guild_id;
      if (!match || typeof guildId2 !== "string" || guildId2 !== match[1]) {
        return jsonResponse({ accepted: true, response: ephemeral("This configuration reset form is invalid or belongs to another server.") });
      }
      const member = payload.member && typeof payload.member === "object" ? payload.member : {};
      const rows = Array.isArray(modal.components) ? modal.components : [];
      const row = rows.length === 1 && rows[0] && typeof rows[0] === "object" ? rows[0] : {};
      const inputs = Array.isArray(row.components) ? row.components : [];
      const input = inputs.length === 1 && inputs[0] && typeof inputs[0] === "object" ? inputs[0] : {};
      if (input.custom_id !== "confirm" || typeof input.value !== "string") {
        return jsonResponse({ accepted: true, response: ephemeral("The confirmation form was invalid. Nothing was changed.") });
      }
      if (input.value.trim() !== "RESET") {
        return jsonResponse({ accepted: true, response: ephemeral("\u274C Confirmation text was not 'RESET'. Nothing was changed.") });
      }
      const user = member.user && typeof member.user === "object" ? member.user : payload.user && typeof payload.user === "object" ? payload.user : {};
      const actorId = user.id;
      if (typeof actorId !== "string" || !/^[0-9]{1,24}$/.test(actorId)) {
        return jsonResponse({ accepted: true, response: ephemeral("Could not verify the acting member. Nothing was changed.") });
      }
      let isAdmin = false;
      try {
        if (typeof member.permissions === "string" && /^[0-9]{1,24}$/.test(member.permissions)) {
          isAdmin = (BigInt(member.permissions) & 8n) !== 0n;
        }
      } catch {
        isAdmin = false;
      }
      const isOwner = await isGuildOwner(guildId2, actorId);
      stage = "config_reset_atomic_rpc";
      const resetRpc = match[2] === "tickets" ? "fylith_reset_ticket_config" : "fylith_reset_guild_config";
      const resetArgs = {
        p_interaction_id: interactionId,
        p_guild_id: guildId2,
        p_actor_id: actorId,
        p_member_role_ids: snowflakeList(member.roles),
        p_is_admin: isAdmin || isOwner
      };
      if (match[2] !== "tickets") resetArgs.p_section = match[2];
      const reset = await callRpc(supabaseUrl, serviceRoleKey, resetRpc, resetArgs);
      if (!reset.ok) {
        console.error("FYLITH_DIAG config_reset_failed", reset.code);
        return diagnosticResponse("config_reset_failed", reset.code);
      }
      const resetResult = reset.data && typeof reset.data === "object" ? reset.data : {};
      if (resetResult.status === "duplicate") return jsonResponse({ accepted: false, duplicate: true }, 409);
      if (resetResult.status === "denied") {
        return jsonResponse({ accepted: true, response: ephemeral("Configured Manager role or Discord administrator required.") });
      }
      if (resetResult.status !== "reset") {
        console.error("FYLITH_DIAG config_reset_invalid_response");
        return diagnosticResponse("config_reset_invalid_response");
      }
      return jsonResponse({ accepted: true, response: ephemeral(`\u2705 Section '${match[2]}' has been reset to defaults.`) });
    }
    const command = payload.data;
    const options = command && typeof command === "object" ? command.options : void 0;
    const firstCommandOption = Array.isArray(options) && options[0] && typeof options[0] === "object" ? options[0] : {};
    const commandGroup = firstCommandOption.type === 2 ? firstCommandOption.name : void 0;
    const nestedCommandOptions = Array.isArray(firstCommandOption.options) ? firstCommandOption.options : [];
    const leafCommandOption = commandGroup && nestedCommandOptions[0] && typeof nestedCommandOptions[0] === "object" ? nestedCommandOptions[0] : firstCommandOption;
    const leafOptions = Array.isArray(leafCommandOption.options) ? leafCommandOption.options : [];
    const subcommand = leafCommandOption.name;
    const guildId = payload.guild_id;
    const commandName = command && typeof command === "object" ? command.name : void 0;
    const atomicManagerRoleUpdate = payload.type === 2 && commandName === "config" && (subcommand === "add-manager-role" || subcommand === "remove-manager-role");
    const atomicSuggestionUpdate = payload.type === 2 && commandName === "suggestions" && (subcommand === "channel" || subcommand === "review-channel");
    const atomicBlacklistUpdate = payload.type === 2 && (commandName === "ticket" || commandName === "gw") && commandGroup === "blacklist" && ["add", "add-role", "remove", "remove-role"].includes(String(subcommand));
    if (!atomicManagerRoleUpdate && !atomicSuggestionUpdate && !atomicBlacklistUpdate) {
      stage = "claim_rpc";
      const claim = await callRpc(supabaseUrl, serviceRoleKey, "fylith_claim_interaction", {
        p_interaction_id: interactionId
      });
      if (!claim.ok) {
        console.error("FYLITH_DIAG claim_rpc_failed", claim.code);
        return diagnosticResponse("claim_rpc_failed", claim.code);
      }
      if (claim.data !== true) return jsonResponse({ accepted: false, duplicate: true }, 409);
    }
    if (command && typeof command === "object" && command.name === "fylith") {
      if (typeof guildId !== "string" || !/^[0-9]{1,24}$/.test(guildId)) {
        return jsonResponse({
          accepted: true,
          response: ephemeral("Use FyLith setup commands inside a server, not in direct messages.")
        });
      }
      if (subcommand === "status") {
        stage = "status_rpc";
        const statusRpcStartedAt = performance.now();
        const status = await callRpc(supabaseUrl, serviceRoleKey, "fylith_guild_is_setup", {
          p_guild_id: guildId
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
          Math.floor((Date.now() - INSTANCE_STARTED_AT) / 1e3)
        );
        const setupStatus = status.data ? "initialized" : "not initialized (run /fylith setup)";
        const content = [
          "Pong! FyLith interaction health check",
          "Supabase: online",
          `Server setup: ${setupStatus}`,
          `Database status-query latency: ${databaseLatencyMs} ms`,
          `Interaction handler time: ${handlerLatencyMs} ms`,
          `Function-instance uptime: ${formatUptime(instanceUptimeSeconds)}`,
          "Instance uptime is not total service uptime; serverless workers can restart at any time."
        ].join(String.fromCharCode(10));
        return jsonResponse({ accepted: true, response: ephemeral(content) });
      }
      if (subcommand === "setup") {
        stage = "setup_permissions";
        const member = payload.member && typeof payload.member === "object" ? payload.member : {};
        const rawPermissions = member.permissions;
        let permissions = 0n;
        try {
          if (typeof rawPermissions !== "string" || !/^[0-9]{1,24}$/.test(rawPermissions)) throw new Error("invalid permissions");
          permissions = BigInt(rawPermissions);
        } catch {
          return jsonResponse({
            accepted: true,
            response: ephemeral("FyLith could not verify your server permissions; ask a manager to run setup.")
          });
        }
        const hasManageGuild = (permissions & 32n) !== 0n;
        const isAdministrator = (permissions & 8n) !== 0n;
        if (!hasManageGuild && !isAdministrator) {
          return jsonResponse({
            accepted: true,
            response: ephemeral("You need Manage Server or Administrator permission to initialize FyLith.")
          });
        }
        stage = "setup_rpc";
        const setup = await callRpc(supabaseUrl, serviceRoleKey, "fylith_setup_guild", {
          p_guild_id: guildId
        });
        if (!setup.ok) {
          console.error("FYLITH_DIAG setup_rpc_failed", setup.code);
          return diagnosticResponse("setup_rpc_failed", setup.code);
        }
        return jsonResponse({
          accepted: true,
          response: ephemeral("FyLith has been initialized for this server. No channels, roles, or permissions were changed.")
        });
      }
    }
    if (payload.type === 2 && (commandName === "ticket" || commandName === "gw") && commandGroup === "blacklist" && ["view", "add-role", "remove-role", "add", "remove", "list", "check"].includes(String(subcommand))) {
      if (typeof guildId !== "string" || !/^[0-9]{1,24}$/.test(guildId)) {
        return jsonResponse({ accepted: true, response: ephemeral("Blacklist commands can only be used inside a server.") });
      }
      const member = payload.member && typeof payload.member === "object" ? payload.member : {};
      const user = member.user && typeof member.user === "object" ? member.user : {};
      const actorId = typeof user.id === "string" ? user.id : "";
      const scope = commandName === "ticket" ? "ticket" : "giveaway";
      if (!/^[0-9]{1,24}$/.test(actorId)) return jsonResponse({ accepted: true, response: ephemeral("Could not verify the acting member.") });
      const token = Deno.env.get("DISCORD_BOT_TOKEN") || "";
      if (!token) return jsonResponse({ accepted: true, response: ephemeral("Blacklist storage is not configured on this serverless runtime.") });
      const configResult = await callRpc(supabaseUrl, serviceRoleKey, "fylith_get_guild_config", { p_guild_id: guildId });
      if (!configResult.ok || !configResult.data || typeof configResult.data !== "object" || Array.isArray(configResult.data)) {
        console.error("FYLITH_DIAG blacklist_config_read_failed", configResult.ok ? "INVALID_RESPONSE" : configResult.code);
        return diagnosticResponse("blacklist_config_read_failed", configResult.ok ? "INVALID_RESPONSE" : configResult.code);
      }
      const config = configResult.data;
      const isOwner = await isGuildOwner(guildId, actorId);
      const guildRoles = await discordApiList(`/guilds/${guildId}/roles`, token);
      if (!guildRoles) return jsonResponse({ accepted: true, response: ephemeral("Could not verify the current server roles. Nothing was changed.") });
      const authorized = await canManageHighStaffPlus(guildId, actorId, member, config, isOwner, guildRoles);
      if (!authorized) return jsonResponse({ accepted: true, response: ephemeral(`High Staff+ or administrator access is required for the ${scope} blacklist.`) });
      const userId = optionSnowflake(leafOptions, "user");
      const roleId = optionSnowflake(leafOptions, "role");
      const reasonOption = findOption(leafOptions, "reason");
      const reason = typeof reasonOption?.value === "string" ? reasonOption.value.trim() : null;
      if (subcommand === "add-role" || subcommand === "remove-role" || subcommand === "add" || subcommand === "remove") {
        const adding = subcommand === "add" || subcommand === "add-role";
        const subjectType = subcommand.endsWith("role") || (subcommand === "add" || subcommand === "remove") && !!roleId ? "role" : "user";
        const subjectId = subjectType === "role" ? roleId : userId;
        const hasExclusiveTarget = subjectType === "role" ? !!roleId && !userId : !!userId && !roleId;
        if (!subjectId || !hasExclusiveTarget) {
          return jsonResponse({ accepted: true, response: ephemeral("Choose exactly one user or role.") });
        }
        if (adding && nestedRecord(config, "blacklists").reason_mandatory !== false && !reason) {
          return jsonResponse({ accepted: true, response: ephemeral("A reason is required for this blacklist.") });
        }
        if (subjectType === "role" && (subjectId === guildId || !guildRoles.some((role) => role && typeof role === "object" && role.id === subjectId))) {
          return jsonResponse({ accepted: true, response: ephemeral("Choose a role from this server.") });
        }
        const update = await callRpc(supabaseUrl, serviceRoleKey, "fylith_update_blacklist", {
          p_interaction_id: interactionId,
          p_guild_id: guildId,
          p_actor_id: actorId,
          p_is_authorized: authorized,
          p_scope: scope,
          p_subject_type: subjectType,
          p_subject_id: subjectId,
          p_action: adding ? "add" : "remove",
          p_reason: reason
        });
        if (!update.ok) {
          console.error("FYLITH_DIAG blacklist_update_failed", update.code);
          return diagnosticResponse("blacklist_update_failed", update.code);
        }
        const updateResult = update.data && typeof update.data === "object" ? update.data : {};
        if (updateResult.status === "duplicate") return jsonResponse({ accepted: false, duplicate: true }, 409);
        if (updateResult.status === "denied") return jsonResponse({ accepted: true, response: ephemeral(`High Staff+ or administrator access is required for the ${scope} blacklist.`) });
        if (updateResult.status === "reason_required") return jsonResponse({ accepted: true, response: ephemeral("A reason is required for this blacklist.") });
        if (updateResult.status !== "updated" && updateResult.status !== "unchanged") return diagnosticResponse("blacklist_update_invalid_response");
        let dmDelivered = false;
        if (adding && subjectType === "user") {
          try {
            const dm = await discordApiJson("/users/@me/channels", token, { method: "POST", body: JSON.stringify({ recipient_id: subjectId }) });
            if (typeof dm?.id === "string") {
              const noun = scope === "ticket" ? "opening tickets" : "entering giveaways";
              const dmMessage = await discordApiJson(`/channels/${dm.id}/messages`, token, {
                method: "POST",
                body: JSON.stringify({ nonce: interactionId, enforce_nonce: true, content: `You have been blacklisted from ${noun} in a server.${reason ? ` Reason: ${reason.slice(0, 900)}` : ""}`, allowed_mentions: { parse: [] } })
              });
              dmDelivered = typeof dmMessage?.id === "string";
            }
          } catch {
            dmDelivered = false;
          }
        }
        const target = subjectType === "role" ? `<@&${subjectId}>` : `<@${subjectId}>`;
        let logDelivered = true;
        const logEnabled = nestedRecord(nestedRecord(config, "logs"), "enabled");
        const eventEnabled = logEnabled[adding ? "blacklist_added" : "blacklist_removed"] !== false;
        const shouldLog = subjectType === "role" ? eventEnabled : nestedRecord(config, "blacklists").log_actions !== false && eventEnabled;
        const logChannelId = nestedRecord(config, "blacklists").log_channel_id ?? nestedRecord(config, "logs").channel_id;
        if (updateResult.status === "updated" && shouldLog && typeof logChannelId === "string" && /^[0-9]{1,24}$/.test(logChannelId)) {
          const logChannel = await discordApiJson(`/channels/${logChannelId}`, token);
          if (logChannel && logChannel.guild_id === guildId && (logChannel.type === 0 || logChannel.type === 5)) {
            const subjectLabel = subjectType === "role" ? "Role" : "User";
            const eventLabel = adding ? "added to" : "removed from";
            const logMessage = await discordApiJson(`/channels/${logChannelId}/messages`, token, {
              method: "POST",
              body: JSON.stringify({
                nonce: interactionId,
                enforce_nonce: true,
                embeds: [{
                  title: adding ? "Blacklist added" : "Blacklist removed",
                  description: `${subjectLabel} ${target} (${subjectId}) ${eventLabel} the ${scope} blacklist by <@${actorId}>.
Reason: ${reason || "\u2014"}`.slice(0, 4e3),
                  color: adding ? 15158332 : 5793266
                }],
                allowed_mentions: { parse: [] }
              })
            });
            logDelivered = !!logMessage;
          } else {
            logDelivered = false;
          }
        } else if (updateResult.status === "updated" && shouldLog) {
          logDelivered = false;
        }
        const suffix = updateResult.status === "unchanged" ? "No matching entry existed." : adding && subjectType === "user" ? `${dmDelivered ? "DM delivered." : "DM could not be delivered."}${shouldLog ? logDelivered ? " Audit posted." : " Audit channel could not be reached." : ""}` : shouldLog ? logDelivered ? " Audit posted." : " Audit channel could not be reached." : "";
        const verb = adding ? "added to" : "removed from";
        return jsonResponse({ accepted: true, response: ephemeral(`${adding ? "\u{1F6AB}" : "\u2705"} ${target} ${verb} the ${scope} blacklist. ${suffix}`) });
      }
      let targetRoleIds = [];
      let targetMemberFound = true;
      if (subcommand === "check") {
        if (!userId) return jsonResponse({ accepted: true, response: ephemeral("Choose a valid server user.") });
        const targetMember = await discordApiJson(`/guilds/${guildId}/members/${userId}`, token);
        targetMemberFound = !!targetMember;
        targetRoleIds = snowflakeList(targetMember?.roles);
      }
      const read = await callRpc(supabaseUrl, serviceRoleKey, "fylith_get_blacklist", {
        p_guild_id: guildId,
        p_scope: scope,
        p_user_id: subcommand === "check" ? userId : null,
        p_role_ids: targetRoleIds,
        p_is_authorized: authorized
      });
      if (!read.ok) {
        console.error("FYLITH_DIAG blacklist_read_failed", read.code);
        return diagnosticResponse("blacklist_read_failed", read.code);
      }
      const data = read.data && typeof read.data === "object" ? read.data : {};
      if (data.status === "denied") return jsonResponse({ accepted: true, response: ephemeral(`High Staff+ or administrator access is required for the ${scope} blacklist.`) });
      if (data.status !== "ok") return diagnosticResponse("blacklist_read_invalid_response");
      const entries = Array.isArray(data.entries) ? data.entries : [];
      if (subcommand === "check") {
        const userEntries = Array.isArray(data.user) ? data.user : [];
        const roleEntries = Array.isArray(data.matching_roles) ? data.matching_roles : [];
        if (userEntries.length) {
          const entry = userEntries[0];
          const embed = { title: `\u{1F6AB} ${scope === "ticket" ? "Ticket" : "Giveaway"} Blacklisted`, description: `<@${userId}> is **blacklisted** from ${scope === "ticket" ? "tickets" : "giveaways"}.`, color: 15158332, fields: [{ name: "Reason", value: String(entry.reason || "\u2014").slice(0, 1024), inline: false }, { name: "Added by", value: String(entry.actor_id || "unknown"), inline: true }, { name: "Added at", value: String(entry.created_at || "unknown").slice(0, 100), inline: true }] };
          return jsonResponse({ accepted: true, response: { type: 4, data: { embeds: [embed], flags: 64, allowed_mentions: { parse: [] } } } });
        }
        if (roleEntries.length) return jsonResponse({ accepted: true, response: ephemeral(`<@${userId}> is blocked by blacklisted role(s): ${roleEntries.map((entry) => `<@&${String(entry.subject_id)}>`).join(", ")}.`) });
        if (!targetMemberFound) return jsonResponse({ accepted: true, response: ephemeral("Cannot verify this user's roles in the server.") });
        return jsonResponse({ accepted: true, response: ephemeral(`<@${userId}> is not on the ${scope} blacklist and no current role match was found.`) });
      }
      const users = entries.filter((entry) => entry.subject_type === "user");
      const roles = entries.filter((entry) => entry.subject_type === "role");
      const render = (items, mention, limit = 30) => items.slice(0, limit).map((entry) => `\u2022 ${mention.replace("{id}", String(entry.subject_id))} \u2014 ${String(entry.reason || "no reason").slice(0, 100)}`).join("\n") || "None";
      if (subcommand === "list") {
        const text = render(users, "<@{id}>");
        return jsonResponse({ accepted: true, response: { type: 4, data: { embeds: [{ title: `${scope === "ticket" ? "Ticket" : "Giveaway"} Blacklist (${users.length} entries)`, description: text.slice(0, 4e3), color: scope === "ticket" ? 10181046 : 15158332 }], flags: 64, allowed_mentions: { parse: [] } } } });
      }
      const viewEmbed = { title: `${scope === "ticket" ? "Ticket" : "Giveaway"} blacklist`, description: "Showing up to 30 users and 30 roles. A matching user or role is blocked.", color: 15158332, fields: [
        { name: "Users", value: render(users, "<@{id}>").slice(0, 1024), inline: false },
        { name: "Roles", value: render(roles, "<@&{id}>").slice(0, 1024), inline: false }
      ] };
      return jsonResponse({ accepted: true, response: { type: 4, data: { embeds: [viewEmbed], flags: 64, allowed_mentions: { parse: [] } } } });
    }
    if (payload.type === 2 && command && typeof command === "object" && command.name === "suggestions" && (subcommand === "channel" || subcommand === "review-channel")) {
      if (typeof guildId !== "string" || !/^[0-9]{1,24}$/.test(guildId)) {
        return jsonResponse({ accepted: true, response: ephemeral("Suggestion channels can only be configured inside a server.") });
      }
      const member = payload.member && typeof payload.member === "object" ? payload.member : {};
      const user = member.user && typeof member.user === "object" ? member.user : {};
      const actorId = typeof user.id === "string" ? user.id : "";
      const commandOptions = Array.isArray(options) && options[0] && typeof options[0] === "object" ? options[0].options : void 0;
      const channelId = optionSnowflake(commandOptions, "channel");
      if (!/^[0-9]{1,24}$/.test(actorId) || !channelId) {
        return jsonResponse({ accepted: true, response: ephemeral("Choose a valid text channel in this server.") });
      }
      const token = Deno.env.get("DISCORD_BOT_TOKEN") || "";
      if (!token) return jsonResponse({ accepted: true, response: ephemeral("Channel configuration is not available on this serverless runtime.") });
      const configResult = await callRpc(supabaseUrl, serviceRoleKey, "fylith_get_guild_config", { p_guild_id: guildId });
      if (!configResult.ok || !configResult.data || typeof configResult.data !== "object" || Array.isArray(configResult.data)) {
        console.error("FYLITH_DIAG suggestions_config_read_failed", configResult.ok ? "INVALID_RESPONSE" : configResult.code);
        return diagnosticResponse("suggestions_config_read_failed", configResult.ok ? "INVALID_RESPONSE" : configResult.code);
      }
      const config = configResult.data;
      const isOwner = await isGuildOwner(guildId, actorId);
      const guildRoles = await discordApiList(`/guilds/${guildId}/roles`, token);
      if (!guildRoles) return jsonResponse({ accepted: true, response: ephemeral("Could not verify current server roles. Nothing was changed.") });
      const isManager = await canManageManagerPlus(guildId, actorId, member, config, isOwner, guildRoles);
      if (!isManager) return jsonResponse({ accepted: true, response: ephemeral("Only Manager+ and administrators can configure suggestion channels.") });
      const channel = await discordApiJson(`/channels/${channelId}`, token);
      if (!channel || channel.guild_id !== guildId || channel.type !== 0 && channel.type !== 5) {
        return jsonResponse({ accepted: true, response: ephemeral("Choose a text channel in this server.") });
      }
      const botUser = await discordApiJson("/users/@me", token);
      const botId = typeof botUser?.id === "string" ? botUser.id : "";
      const botMember = botId ? await discordApiJson(`/guilds/${guildId}/members/${botId}`, token) : null;
      if (!botMember) return jsonResponse({ accepted: true, response: ephemeral("The bot member is unavailable. Nothing was changed.") });
      const overwrites = Array.isArray(channel.permission_overwrites) ? channel.permission_overwrites : [];
      const botPermissions = channelPermissions(guildId, botId, snowflakeList(botMember.roles), guildRoles, overwrites, false);
      const needed = 1n << 10n | 1n << 11n | 1n << 14n;
      if ((botPermissions & needed) !== needed) {
        return jsonResponse({ accepted: true, response: ephemeral("The bot needs View Channel, Send Messages, and Embed Links in this destination.") });
      }
      if (subcommand === "review-channel") {
        const roleRecords = guildRoles.filter((role) => !!role && typeof role === "object" && !Array.isArray(role));
        const managerRoleIds = snowflakeList(nestedRecord(config, "roles").manager_role_ids);
        const configuredPositions = roleRecords.filter((role) => typeof role.id === "string" && managerRoleIds.includes(role.id)).map((role) => typeof role.position === "number" ? role.position : -1).filter((position) => position >= 0);
        const threshold = configuredPositions.length ? Math.min(...configuredPositions) : Number.POSITIVE_INFINITY;
        const privilegedRoles = new Set(roleRecords.filter((role) => typeof role.id === "string" && (managerRoleIds.includes(role.id) || configuredPositions.length > 0 && typeof role.position === "number" && role.position > threshold)).map((role) => String(role.id)));
        const everyonePermissions = roleRecords.find((role) => role.id === guildId);
        if (everyonePermissions && (roleChannelPermissions(guildId, everyonePermissions, overwrites) & 1n << 10n) !== 0n) {
          return jsonResponse({ accepted: true, response: ephemeral("The staff review channel must not be visible to @everyone.") });
        }
        for (const role of roleRecords) {
          const roleId = typeof role.id === "string" ? role.id : "";
          if (!roleId || roleId === guildId || privilegedRoles.has(roleId) || (parsePermission(role.permissions) & 8n) !== 0n) continue;
          if ((roleChannelPermissions(guildId, role, overwrites) & 1n << 10n) !== 0n) {
            return jsonResponse({ accepted: true, response: ephemeral("The staff review channel is visible to a non-Manager role. Review its permissions first.") });
          }
        }
        for (const raw of overwrites) {
          if (!raw || typeof raw !== "object" || Array.isArray(raw)) continue;
          const overwrite = raw;
          if (overwrite.type === 1 && overwrite.id !== botId && (parsePermission(overwrite.allow) & 1n << 10n) !== 0n) {
            return jsonResponse({ accepted: true, response: ephemeral("The staff review channel has a direct member access grant that could not be verified as Manager+. Remove that overwrite first.") });
          }
        }
      }
      const update = await callRpc(supabaseUrl, serviceRoleKey, "fylith_set_suggestion_channel", {
        p_interaction_id: interactionId,
        p_guild_id: guildId,
        p_actor_id: actorId,
        p_member_role_ids: snowflakeList(member.roles),
        p_is_authorized: isManager,
        p_channel_id: channelId,
        p_kind: subcommand === "channel" ? "public" : "review"
      });
      if (!update.ok) {
        console.error("FYLITH_DIAG suggestions_channel_update_failed", update.code);
        return diagnosticResponse("suggestions_channel_update_failed", update.code);
      }
      const updateResult = update.data && typeof update.data === "object" ? update.data : {};
      if (updateResult.status === "duplicate") return jsonResponse({ accepted: false, duplicate: true }, 409);
      if (updateResult.status === "denied") return jsonResponse({ accepted: true, response: ephemeral("Only Manager+ and administrators can configure suggestion channels.") });
      if (updateResult.status !== "updated") return diagnosticResponse("suggestions_channel_update_invalid_response");
      const label = subcommand === "channel" ? "Public suggestions" : "Staff review";
      return jsonResponse({ accepted: true, response: ephemeral(`${label} channel set to <#${channelId}>.`) });
    }
    if (payload.type === 2 && command && typeof command === "object" && command.name === "announce" && (subcommand === "plain" || subcommand === "embed")) {
      if (typeof guildId !== "string" || !/^[0-9]{1,24}$/.test(guildId)) {
        return jsonResponse({ accepted: true, response: ephemeral("Announcements can only be posted inside a server.") });
      }
      const member = payload.member && typeof payload.member === "object" ? payload.member : {};
      const user = member.user && typeof member.user === "object" ? member.user : {};
      const actorId = typeof user.id === "string" ? user.id : "";
      if (!/^[0-9]{1,24}$/.test(actorId)) {
        return jsonResponse({ accepted: true, response: ephemeral("Could not verify the acting member.") });
      }
      const commandOptions = Array.isArray(options) && options[0] && typeof options[0] === "object" ? options[0].options : void 0;
      const titleOption = findOption(commandOptions, "title");
      const messageOption = findOption(commandOptions, "message");
      const messageText = typeof messageOption?.value === "string" ? messageOption.value.trim() : "";
      const titleText = typeof titleOption?.value === "string" ? titleOption.value.trim() : "";
      if (!messageText || messageText.length > (subcommand === "plain" ? 2e3 : 4e3) || subcommand === "embed" && (!titleText || titleText.length > 256)) {
        return jsonResponse({ accepted: true, response: ephemeral(subcommand === "plain" ? "Enter announcement text of 1\u20132000 characters." : "Use a title up to 256 characters and message up to 4000 characters.") });
      }
      const token = Deno.env.get("DISCORD_BOT_TOKEN") || "";
      if (!token) return jsonResponse({ accepted: true, response: ephemeral("Announcement delivery is not configured on this serverless runtime.") });
      const configResult = await callRpc(supabaseUrl, serviceRoleKey, "fylith_get_guild_config", { p_guild_id: guildId });
      if (!configResult.ok || !configResult.data || typeof configResult.data !== "object" || Array.isArray(configResult.data)) {
        console.error("FYLITH_DIAG announce_config_read_failed", configResult.ok ? "INVALID_RESPONSE" : configResult.code);
        return diagnosticResponse("announce_config_read_failed", configResult.ok ? "INVALID_RESPONSE" : configResult.code);
      }
      const config = configResult.data;
      const isOwner = await isGuildOwner(guildId, actorId);
      const guildRoles = await discordApiList(`/guilds/${guildId}/roles`, token);
      if (!guildRoles) return jsonResponse({ accepted: true, response: ephemeral("Could not verify current server roles. Nothing was posted.") });
      if (!await canManageManagerPlus(guildId, actorId, member, config, isOwner, guildRoles)) {
        return jsonResponse({ accepted: true, response: ephemeral("Only Manager+ and administrators can send announcements.") });
      }
      const channelOption = optionSnowflake(commandOptions, "channel");
      const currentChannel = payload.channel_id;
      const channelId = channelOption || (typeof currentChannel === "string" && /^[0-9]{1,24}$/.test(currentChannel) ? currentChannel : null);
      if (!channelId) return jsonResponse({ accepted: true, response: ephemeral("Choose a text channel in this server.") });
      const channel = await discordApiJson(`/channels/${channelId}`, token);
      if (!channel || channel.guild_id !== guildId || channel.type !== 0 && channel.type !== 5) {
        return jsonResponse({ accepted: true, response: ephemeral("Choose a text channel in this server.") });
      }
      const botUser = await discordApiJson("/users/@me", token);
      const botId = typeof botUser?.id === "string" ? botUser.id : "";
      const botMember = botId ? await discordApiJson(`/guilds/${guildId}/members/${botId}`, token) : null;
      if (!botMember) return jsonResponse({ accepted: true, response: ephemeral("The bot member is unavailable. Nothing was posted.") });
      const actorRoleIds = snowflakeList(member.roles);
      const botRoleIds = snowflakeList(botMember.roles);
      const overwrites = Array.isArray(channel.permission_overwrites) ? channel.permission_overwrites : [];
      const actorPermissions = channelPermissions(guildId, actorId, actorRoleIds, guildRoles, overwrites, isOwner);
      const botPermissions = channelPermissions(guildId, botId, botRoleIds, guildRoles, overwrites, false);
      const viewBit = 1n << 10n;
      const sendBit = 1n << 11n;
      const embedBit = 1n << 14n;
      const mentionEveryoneBit = 1n << 17n;
      if ((actorPermissions & viewBit) === 0n || (actorPermissions & sendBit) === 0n || (botPermissions & viewBit) === 0n || (botPermissions & sendBit) === 0n || subcommand === "embed" && (botPermissions & embedBit) === 0n) {
        return jsonResponse({ accepted: true, response: ephemeral("You and the bot must be able to view and send in the destination; the bot also needs Embed Links for embeds.") });
      }
      const mentionsOption = findOption(commandOptions, "mentions");
      const mentionsEnabled = mentionsOption?.value === true;
      const mentionSource = messageText;
      const hasEveryoneMention = /@everyone|@here/.test(mentionSource);
      const roleMentions = [...mentionSource.matchAll(/<@&([0-9]{1,24})>/g)].map((match) => match[1]);
      if (mentionsEnabled) {
        if (hasEveryoneMention && ((actorPermissions & mentionEveryoneBit) === 0n || (botPermissions & mentionEveryoneBit) === 0n)) {
          return jsonResponse({ accepted: true, response: ephemeral("Both you and the bot need Mention Everyone to send @everyone or @here.") });
        }
        const roleRecords = guildRoles.filter((role) => !!role && typeof role === "object" && !Array.isArray(role));
        for (const mentionedRoleId of roleMentions) {
          const mentionedRole = roleRecords.find((role) => role.id === mentionedRoleId);
          if (!mentionedRole || mentionedRoleId === guildId) {
            return jsonResponse({ accepted: true, response: ephemeral("The message contains a role mention that is not a role in this server.") });
          }
          if (mentionedRole.mentionable !== true && ((actorPermissions & mentionEveryoneBit) === 0n || (botPermissions & mentionEveryoneBit) === 0n)) {
            return jsonResponse({ accepted: true, response: ephemeral("Both you and the bot need Mention Everyone to notify a non-mentionable role.") });
          }
        }
      }
      const content = subcommand === "plain" ? messageText : mentionsEnabled ? (mentionSource.match(/@everyone|@here|<@!?[0-9]{1,24}>|<@&[0-9]{1,24}>/g) || []).join(" ") || void 0 : void 0;
      const allowedMentions = mentionsEnabled ? { parse: ["everyone", "roles", "users"], replied_user: false } : { parse: [], replied_user: false };
      const postBody = {
        nonce: interactionId,
        enforce_nonce: true,
        allowed_mentions: allowedMentions
      };
      if (content) postBody.content = content;
      if (subcommand === "embed") postBody.embeds = [{ title: titleText, description: messageText, color: 5793266 }];
      const posted = await discordApiJson(`/channels/${channelId}/messages`, token, {
        method: "POST",
        body: JSON.stringify(postBody)
      });
      if (!posted || typeof posted.id !== "string") {
        console.error("FYLITH_DIAG announce_post_unconfirmed");
        return jsonResponse({ accepted: true, response: ephemeral("Could not confirm the announcement. Check the destination before retrying to avoid a duplicate.") });
      }
      return jsonResponse({ accepted: true, response: ephemeral(`Announcement posted in <#${channelId}>. ${mentionsEnabled ? "Mentions were enabled for this command." : "Mentions were disabled for this command."}`) });
    }
    if (payload.type === 2 && command && typeof command === "object" && command.name === "config" && (subcommand === "view" || subcommand === "check" || subcommand === "permissions" || subcommand === "reset" || subcommand === "add-manager-role" || subcommand === "remove-manager-role")) {
      if (typeof guildId !== "string" || !/^[0-9]{1,24}$/.test(guildId)) {
        return jsonResponse({ accepted: true, response: ephemeral("This command is only available inside a server.") });
      }
      const member = payload.member && typeof payload.member === "object" ? payload.member : {};
      const configResult = await callRpc(supabaseUrl, serviceRoleKey, "fylith_get_guild_config", {
        p_guild_id: guildId
      });
      if (!configResult.ok || !configResult.data || typeof configResult.data !== "object" || Array.isArray(configResult.data)) {
        console.error("FYLITH_DIAG config_read_failed", configResult.ok ? "INVALID_RESPONSE" : configResult.code);
        return diagnosticResponse("config_read_failed", configResult.ok ? "INVALID_RESPONSE" : configResult.code);
      }
      const config = configResult.data;
      const commandUser = member.user && typeof member.user === "object" ? member.user : payload.user && typeof payload.user === "object" ? payload.user : {};
      const actorId = typeof commandUser.id === "string" ? commandUser.id : "";
      const isOwner = await isGuildOwner(guildId, actorId);
      if (!isOwner && !canManageExactConfig(member, config)) {
        return jsonResponse({
          accepted: true,
          response: ephemeral("Configured Manager role or Discord administrator required.")
        });
      }
      if (subcommand === "check") {
        const token = Deno.env.get("DISCORD_BOT_TOKEN") || "";
        if (!token) return jsonResponse({ accepted: true, response: ephemeral("Setup check is not configured on this serverless runtime.") });
        const [guildRoles, guildChannels, botUser] = await Promise.all([
          discordApiList(`/guilds/${guildId}/roles`, token),
          discordApiList(`/guilds/${guildId}/channels`, token),
          discordApiJson("/users/@me", token)
        ]);
        const botId = typeof botUser?.id === "string" ? botUser.id : "";
        const botMember = botId ? await discordApiJson(`/guilds/${guildId}/members/${botId}`, token) : null;
        if (!guildRoles || !guildChannels || !botMember) {
          return jsonResponse({ accepted: true, response: ephemeral("Could not verify current server roles, channels, or bot permissions. Try again shortly.") });
        }
        const roleRecords = guildRoles.filter((role) => !!role && typeof role === "object" && !Array.isArray(role));
        const channelRecords = guildChannels.filter((channel) => !!channel && typeof channel === "object" && !Array.isArray(channel));
        const roleIds = new Set(roleRecords.map((role) => String(role.id)));
        const channelById = new Map(channelRecords.map((channel) => [String(channel.id), channel]));
        const attention = [];
        const passed = [];
        const roleConfig = nestedRecord(config, "roles");
        const configuredManagerRoles = snowflakeList(roleConfig.manager_role_ids);
        if (!configuredManagerRoles.length) attention.push("No Manager role is configured.");
        else if (configuredManagerRoles.some((id) => !roleIds.has(id))) attention.push("One or more configured Manager roles are missing from Discord.");
        else passed.push(`${configuredManagerRoles.length} Manager role(s) exist in Discord.`);
        const configuredStaffRoles = snowflakeList(roleConfig.staff_team_role_ids);
        if (!configuredStaffRoles.length) attention.push("No Staff Team role is configured.");
        else if (configuredStaffRoles.some((id) => !roleIds.has(id))) attention.push("One or more configured Staff Team roles are missing from Discord.");
        else passed.push(`${configuredStaffRoles.length} Staff Team role(s) exist in Discord.`);
        for (const [key, value] of Object.entries(roleConfig)) {
          for (const id of snowflakeList(value)) if (!roleIds.has(id)) attention.push(`Missing role ${id} in ${key}.`);
        }
        const channelsConfig = nestedRecord(config, "channels");
        const requiredChannels = [
          "general_panel_channel_id",
          "staff_panel_channel_id",
          "general_ticket_category_id",
          "staff_report_category_id",
          "ticket_log_channel_id",
          "ticket_created_log_channel_id",
          "transcript_channel_id",
          "giveaway_announcement_channel_id",
          "giveaway_log_channel_id",
          "winner_ticket_log_channel_id",
          "winner_ticket_category_id",
          "suggestions_channel_id",
          "suggestions_review_channel_id"
        ];
        for (const key of requiredChannels) {
          const channelId = channelsConfig[key];
          if (typeof channelId !== "string" || !/^[0-9]{1,24}$/.test(channelId)) attention.push(`${key} is not configured.`);
        }
        const botRoleIds = snowflakeList(botMember.roles);
        for (const [key, rawId] of Object.entries(channelsConfig)) {
          if (typeof rawId !== "string" || !/^[0-9]{1,24}$/.test(rawId)) continue;
          const channel = channelById.get(rawId);
          if (!channel || channel.guild_id !== guildId) {
            attention.push(`${key} points to a missing or cross-server channel.`);
            continue;
          }
          const category = key.endsWith("category_id");
          if (category ? channel.type !== 4 : channel.type !== 0 && channel.type !== 5) {
            attention.push(`${key} points to the wrong channel type.`);
            continue;
          }
          const overwriteRecords = Array.isArray(channel.permission_overwrites) ? channel.permission_overwrites : [];
          const permissions = channelPermissions(guildId, botId, botRoleIds, guildRoles, overwriteRecords, false);
          const viewBit = 1n << 10n;
          const sendBit = 1n << 11n;
          const embedBit = 1n << 14n;
          const manageChannelsBit = 1n << 4n;
          const needed = category ? viewBit | manageChannelsBit : viewBit | sendBit | embedBit;
          if ((permissions & needed) !== needed) attention.push(`Bot permissions are incomplete for ${key}.`);
        }
        if (attention.length === 0) passed.push("All checked configured roles and channels exist, with required bot access.");
        const embed = {
          title: "Bot setup check",
          description: "Read-only checks against the current server configuration. Review member-specific overwrites and sensitive-channel privacy manually.",
          color: attention.length ? 15105570 : 3066993,
          fields: [
            { name: "Needs attention", value: (attention.length ? attention.map((line) => `\u2022 ${line}`).join("\n") : "No issues found in these checks.").slice(0, 1024), inline: false },
            { name: "Checks passed", value: (passed.length ? passed.map((line) => `\u2022 ${line}`).join("\n") : "None.").slice(0, 1024), inline: false }
          ]
        };
        return jsonResponse({ accepted: true, response: { type: 4, data: { embeds: [embed], flags: 64, allowed_mentions: { parse: [] } } } });
      }
      if (subcommand === "add-manager-role" || subcommand === "remove-manager-role") {
        const commandOptions = Array.isArray(options) && options[0] && typeof options[0] === "object" ? options[0].options : void 0;
        const roleOption = Array.isArray(commandOptions) && commandOptions[0] && typeof commandOptions[0] === "object" ? commandOptions[0] : {};
        const roleId = roleOption.name === "role" && typeof roleOption.value === "string" ? roleOption.value : "";
        const commandUser2 = member.user && typeof member.user === "object" ? member.user : payload.user && typeof payload.user === "object" ? payload.user : {};
        const actorId2 = typeof commandUser2.id === "string" ? commandUser2.id : "";
        if (!/^[0-9]{1,24}$/.test(roleId) || roleId === guildId || !/^[0-9]{1,24}$/.test(actorId2)) {
          return jsonResponse({ accepted: true, response: ephemeral("Choose a valid server role. Nothing was changed.") });
        }
        stage = "config_manager_role_rpc";
        const update = await callRpc(supabaseUrl, serviceRoleKey, "fylith_update_manager_role", {
          p_interaction_id: interactionId,
          p_guild_id: guildId,
          p_actor_id: actorId2,
          p_member_role_ids: snowflakeList(member.roles),
          p_is_admin: isOwner || (() => {
            try {
              return typeof member.permissions === "string" && /^[0-9]{1,24}$/.test(member.permissions) && (BigInt(member.permissions) & 8n) !== 0n;
            } catch {
              return false;
            }
          })(),
          p_role_id: roleId,
          p_action: subcommand === "add-manager-role" ? "add" : "remove"
        });
        if (!update.ok) {
          console.error("FYLITH_DIAG config_manager_role_failed", update.code);
          return diagnosticResponse("config_manager_role_failed", update.code);
        }
        const updateResult = update.data && typeof update.data === "object" ? update.data : {};
        if (updateResult.status === "duplicate") return jsonResponse({ accepted: false, duplicate: true }, 409);
        if (updateResult.status === "denied") {
          return jsonResponse({ accepted: true, response: ephemeral("Configured Manager role or Discord administrator required.") });
        }
        if (updateResult.status === "limit") {
          return jsonResponse({ accepted: true, response: ephemeral("This server already has 25 Manager roles. Remove one before adding another.") });
        }
        if (updateResult.status !== "updated" && updateResult.status !== "unchanged") {
          console.error("FYLITH_DIAG config_manager_role_invalid_response");
          return diagnosticResponse("config_manager_role_invalid_response");
        }
        const roleAction = subcommand === "add-manager-role" ? "added as" : "removed from";
        const roleResult = updateResult.status === "unchanged" ? "was already in that state" : `${roleAction} the Manager access list`;
        return jsonResponse({ accepted: true, response: ephemeral(`\u2705 <@&${roleId}> ${roleResult}.`) });
      }
      if (subcommand === "reset") {
        const commandOptions = Array.isArray(options) && options[0] && typeof options[0] === "object" ? options[0].options : void 0;
        const sectionOption = Array.isArray(commandOptions) && commandOptions[0] && typeof commandOptions[0] === "object" ? commandOptions[0].value : void 0;
        const resetSections = ["all", "tickets", "giveaways", "roles", "channels", "logs", "blacklists"];
        if (typeof sectionOption !== "string" || !resetSections.includes(sectionOption)) {
          return jsonResponse({ accepted: true, response: ephemeral("Choose a supported configuration section to reset.") });
        }
        const customId = `config-reset:${guildId}:${sectionOption}`;
        const label = `Type RESET to confirm resetting '${sectionOption}'`.slice(0, 45);
        return jsonResponse({
          accepted: true,
          response: {
            type: 9,
            data: {
              custom_id: customId,
              title: `Reset ${sectionOption}`.slice(0, 45),
              components: [{
                type: 1,
                components: [{
                  type: 4,
                  custom_id: "confirm",
                  style: 1,
                  label,
                  required: true,
                  max_length: 10
                }]
              }]
            }
          }
        });
      }
      return jsonResponse({
        accepted: true,
        response: {
          type: 4,
          data: {
            embeds: [subcommand === "permissions" ? configPermissionsEmbed(guildId, config) : configEmbed(guildId, config)],
            flags: 64,
            allowed_mentions: { parse: [] }
          }
        }
      });
    }
    return jsonResponse({ accepted: true });
  } catch (error) {
    const exceptionName = error instanceof Error && /^[A-Za-z0-9_]{1,40}$/.test(error.name) ? error.name : "unknown";
    console.error("FYLITH_DIAG unexpected_failure", stage, exceptionName);
    if (signatureVerified) return diagnosticResponse(`runtime_${stage}`, exceptionName);
    return jsonResponse({ error: "Internal server error." }, 500);
  }
});
