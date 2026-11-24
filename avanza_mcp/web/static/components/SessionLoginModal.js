// Add an Avanza tenant session (or re-authenticate one) from the web.
import { defineComponent, ref, computed, watch } from "vue";
import { store, toast } from "../store.js";
import { addSession, addSavedSessions } from "../actions.js";

const PROFILE_STORAGE_KEY = "avanza.web.onePasswordProfiles.v1";

function loadProfiles() {
  try {
    const parsed = JSON.parse(localStorage.getItem(PROFILE_STORAGE_KEY) || "[]");
    if (!Array.isArray(parsed)) return [];
    return normalizeProfiles(parsed
      .filter((item) => item && typeof item === "object" && item.op_item)
      .map((item) => ({
        id: String(item.id || `${item.op_item}:${item.op_vault || ""}`),
        label: String(item.label || item.op_item),
        op_item: String(item.op_item || ""),
        op_vault: String(item.op_vault || ""),
      })));
  } catch {
    return [];
  }
}

function normalizeProfiles(profiles) {
  const seenIds = new Set();
  const normalized = [];
  for (const item of profiles) {
    const opItem = String(item.op_item || "").trim();
    if (!opItem) continue;
    const opVault = String(item.op_vault || "").trim();
    let id = String(item.id || `${opItem}:${opVault}`).trim();
    if (!id || seenIds.has(id)) {
      id = `${opItem}:${opVault}`;
    }
    if (seenIds.has(id)) {
      id = newProfileId();
    }
    seenIds.add(id);
    normalized.push({
      id,
      label: String(item.label || opItem).trim() || opItem,
      op_item: opItem,
      op_vault: opVault,
    });
  }
  return normalized;
}

function saveProfiles(profiles) {
  const cleaned = normalizeProfiles(profiles).map((item) => ({
    id: item.id,
    label: item.label,
    op_item: item.op_item,
    op_vault: item.op_vault,
  }));
  localStorage.setItem(PROFILE_STORAGE_KEY, JSON.stringify(cleaned));
}

function newProfileId() {
  if (globalThis.crypto?.randomUUID) return globalThis.crypto.randomUUID();
  return `profile-${Date.now()}-${Math.random().toString(16).slice(2)}`;
}

export default defineComponent({
  name: "SessionLoginModal",
  props: {
    open: { type: Boolean, default: false },
    reauthSessionId: { type: String, default: "" },
  },
  emits: ["close", "done"],
  setup(props, { emit }) {
    const mode = ref("credentials");
    const username = ref(""); const password = ref(""); const totp = ref("");
    const opItem = ref(""); const opVault = ref(""); const label = ref("");
    const busy = ref(false); const error = ref("");
    const savedProfiles = ref(loadProfiles());
    const selectedProfileId = ref("");
    const rememberProfile = ref(true);
    const batchResults = ref([]);
    const allSaved = computed(() => mode.value === "1password" && !props.reauthSessionId
      && selectedProfileId.value === null && savedProfiles.value.length > 0);

    const reauthTarget = computed(() =>
      store.sessions.find((s) => s.session_id === props.reauthSessionId));

    watch(() => [props.open, props.reauthSessionId], ([isOpen]) => {
      if (isOpen) {
        error.value = ""; password.value = ""; totp.value = "";
        batchResults.value = [];
        savedProfiles.value = loadProfiles();
        mode.value = savedProfiles.value.length ? "1password" : "credentials";
        selectedProfileId.value = savedProfiles.value.length && !props.reauthSessionId ? null : "";
        if (!props.reauthSessionId) label.value = "";
        opItem.value = ""; opVault.value = "";
      }
    }, { immediate: true });

    function chooseMode(next) {
      mode.value = next;
      batchResults.value = [];
      selectedProfileId.value = next === "1password" && savedProfiles.value.length && !props.reauthSessionId ? null : "";
    }

    function persistProfiles() {
      savedProfiles.value = normalizeProfiles(savedProfiles.value);
      saveProfiles(savedProfiles.value);
    }

    function selectedProfile() {
      return savedProfiles.value.find((item) => item.id === selectedProfileId.value) || null;
    }

    function applySelectedProfile() {
      batchResults.value = [];
      const profile = selectedProfile();
      if (!profile) {
        opItem.value = ""; opVault.value = "";
        if (!props.reauthSessionId) label.value = "";
        return;
      }
      mode.value = "1password";
      opItem.value = profile.op_item;
      opVault.value = profile.op_vault;
      label.value = profile.label;
    }

    function selectedMatchesCurrentProfile() {
      const profile = selectedProfile();
      return Boolean(profile && profile.op_item === opItem.value.trim() && profile.op_vault === opVault.value.trim());
    }

    function detachSelectedProfile() {
      selectedProfileId.value = "";
    }

    function forgetSelectedProfile() {
      if (!selectedProfile()) return;
      savedProfiles.value = savedProfiles.value.filter((item) => item.id !== selectedProfileId.value);
      selectedProfileId.value = savedProfiles.value.length && !props.reauthSessionId ? null : "";
      opItem.value = ""; opVault.value = "";
      batchResults.value = [];
      persistProfiles();
      toast("Saved 1Password profile forgotten", "info");
    }

    function rememberCurrentProfile(result) {
      if (mode.value !== "1password" || !rememberProfile.value || !opItem.value.trim()) return;
      const session = (result.sessions || []).find((item) => item.session_id === result.session_id);
      const profile = {
        id: selectedMatchesCurrentProfile() ? selectedProfile().id : newProfileId(),
        label: label.value.trim() || session?.label || opItem.value.trim(),
        op_item: opItem.value.trim(),
        op_vault: opVault.value.trim(),
      };
      const existingIndex = savedProfiles.value.findIndex(
        (item) => item.op_item === profile.op_item && item.op_vault === profile.op_vault
      );
      if (existingIndex >= 0) {
        profile.id = savedProfiles.value[existingIndex].id;
        savedProfiles.value.splice(existingIndex, 1, profile);
      } else {
        savedProfiles.value.push(profile);
      }
      selectedProfileId.value = profile.id;
      persistProfiles();
    }

    async function submitSelectedProfile() {
      applySelectedProfile();
      await submit();
    }

    async function submit() {
      if (busy.value) return;
      busy.value = true;
      error.value = "";
      batchResults.value = [];
      try {
        if (allSaved.value) {
          if (savedProfiles.value.length > 32) throw new Error("All Saved supports at most 32 profiles per batch. Select individual profiles for additional sign-ins.");
          const profiles = savedProfiles.value.map(({ id, label, op_item, op_vault }) => ({ id, label, op_item, op_vault }));
          const result = await addSavedSessions(profiles);
          batchResults.value = result.results || [];
          error.value = result.failed ? `${result.failed} saved profile(s) could not sign in.` : "";
          if (result.hydration_error) error.value += ` Refresh failed: ${result.hydration_error}`;
          toast(`${result.completed} saved profile(s) ready${result.failed ? `, ${result.failed} failed` : ""}`, result.failed ? "error" : "success");
          emit("done");
          return;
        }
        const profile = selectedProfile();
        const activeMode = mode.value;
        const body = { mode: activeMode, label: profile ? profile.label : label.value };
        if (props.reauthSessionId) body.refresh_session_id = props.reauthSessionId;
        if (activeMode === "credentials") {
          body.username = username.value; body.password = password.value; body.totp = totp.value;
        } else {
          body.op_item = profile ? profile.op_item : opItem.value;
          body.op_vault = profile ? profile.op_vault : opVault.value;
        }
        const result = await addSession(body);
        try {
          rememberCurrentProfile(result);
        } catch {
          toast("Signed in, but this browser could not save the profile", "error");
        }
        toast(props.reauthSessionId ? "Session re-authenticated" : "Session added", "success");
        password.value = ""; totp.value = "";
        emit("done"); emit("close");
      } catch (exc) {
        error.value = exc.payload?.detail || exc.message;
      } finally {
        password.value = ""; totp.value = "";
        busy.value = false;
        store.loginProgress = null;
      }
    }

    return {
      props, emit, mode, username, password, totp, opItem, opVault, label, busy, error,
      savedProfiles, selectedProfileId, rememberProfile, applySelectedProfile,
      detachSelectedProfile, forgetSelectedProfile, submitSelectedProfile, submit, reauthTarget, store,
      chooseMode, allSaved, batchResults,
    };
  },
  template: `
    <div v-if="props.open" class="modal-backdrop" @click.self="!busy && emit('close')">
      <div class="modal-card fade-in" role="dialog" aria-modal="true"
           :style="{ maxHeight: 'calc(100dvh - 40px)', overflowY: 'auto', overflowWrap: 'anywhere' }">
        <h2>{{ reauthTarget ? "Re-authenticate " + reauthTarget.label : "Add Avanza session" }}</h2>
        <div class="tab-row">
          <button :disabled="busy" :class="{ active: mode === 'credentials' }" @click="chooseMode('credentials')">Credentials</button>
          <button :disabled="busy" :class="{ active: mode === '1password' }" @click="chooseMode('1password')">1Password CLI</button>
        </div>
        <div v-if="mode === '1password' && savedProfiles.length" class="profile-picker">
          <div class="field">
            <label>Saved profile</label>
            <select v-model="selectedProfileId" :disabled="busy" @change="applySelectedProfile" aria-label="Saved 1Password profile">
              <option v-if="!props.reauthSessionId" :value="null">All Saved</option>
              <option value="">New profile...</option>
              <option v-for="profile in savedProfiles" :key="profile.id" :value="profile.id">
                {{ profile.label }}
              </option>
            </select>
          </div>
          <button type="button" class="primary" :disabled="busy || (!allSaved && !selectedProfileId)" @click="submitSelectedProfile">
            Sign in saved
          </button>
          <button type="button" class="ghost" :disabled="busy || !selectedProfileId" @click="forgetSelectedProfile">
            Forget
          </button>
        </div>
        <form @submit.prevent="submit">
          <template v-if="mode === 'credentials'">
            <div class="field"><label>Username</label><input v-model="username" :disabled="busy" autocomplete="off"></div>
            <div class="field-row">
              <div class="field"><label>Password</label><input v-model="password" :disabled="busy" type="password" autocomplete="off"></div>
              <div class="field"><label>TOTP</label><input v-model="totp" :disabled="busy" inputmode="numeric" maxlength="8" autocomplete="off"></div>
            </div>
          </template>
          <template v-else-if="!allSaved">
            <div class="field"><label>1Password item</label><input v-model="opItem" :disabled="busy" autocomplete="off" @input="detachSelectedProfile"></div>
            <div class="field"><label>Vault (optional)</label><input v-model="opVault" :disabled="busy" autocomplete="off" @input="detachSelectedProfile"></div>
            <label class="check-row">
              <input type="checkbox" v-model="rememberProfile" :disabled="busy">
              Remember this 1Password item name on this browser
            </label>
            <div class="form-hint">Only the 1Password item name, vault, and display label are stored locally.</div>
          </template>
          <div class="field" v-if="!props.reauthSessionId && !allSaved"><label>Session label (optional)</label><input v-model="label" :disabled="busy" autocomplete="off"></div>
          <div class="progress-line" aria-live="polite">
            <template v-if="busy">
              <span class="spinner"></span>
              <span :style="{ minWidth: '0' }">
                <template v-if="allSaved && store.loginProgress?.position">{{ store.loginProgress.position }}/{{ store.loginProgress.total }} {{ store.loginProgress.label }}:</template>
                {{ store.loginProgress?.message || "Connecting..." }}
              </span>
            </template>
          </div>
          <div class="error" role="alert">{{ error }}</div>
          <ul v-if="batchResults.length" aria-label="Saved sign-in results" aria-live="polite">
            <li v-for="result in batchResults" :key="result.profile_id">
              <strong>{{ result.label || result.profile_id }}</strong>: {{ result.status }}<span v-if="result.detail"> - {{ result.detail }}</span>
            </li>
          </ul>
          <div class="modal-actions">
            <button type="button" class="ghost" :disabled="busy" @click="emit('close')">{{ batchResults.length ? "Done" : "Cancel" }}</button>
            <button type="submit" class="primary" :disabled="busy">{{ busy ? "Signing in..." : allSaved ? "Sign in All Saved" : "Sign in" }}</button>
          </div>
        </form>
      </div>
    </div>
  `,
});
