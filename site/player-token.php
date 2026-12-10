<?php
declare(strict_types=1);
/**
 * Token-Prüfung für login.php / media.php / live-*.
 * Multi-User: exp.userId.hmac(exp|userId, password_hash|user_rev|global_rev)
 * Legacy (Einzel-Hash): exp.hmac(exp, password_hash|auth_rev)
 */

function websdr_auth_rev(): string
{
    return defined('WEBSDR_PLAYER_AUTH_REV') ? (string)WEBSDR_PLAYER_AUTH_REV : '';
}

function websdr_users(): array
{
    static $cache = null;
    if ($cache !== null) {
        return $cache;
    }
    $cache = [];
    if (!defined('WEBSDR_PLAYER_USERS_JSON') || WEBSDR_PLAYER_USERS_JSON === '') {
        return $cache;
    }
    $data = json_decode((string)WEBSDR_PLAYER_USERS_JSON, true);
    if (!is_array($data)) {
        return $cache;
    }
    foreach ($data as $u) {
        if (!is_array($u)) {
            continue;
        }
        $id = (string)($u['id'] ?? '');
        $hash = (string)($u['password_hash'] ?? '');
        if ($id === '' || $hash === '') {
            continue;
        }
        $cache[] = [
            'id' => $id,
            'username' => (string)($u['username'] ?? ''),
            'password_hash' => $hash,
            'enabled' => !empty($u['enabled']),
            'relay_ids' => array_values(array_filter(array_map('strval', (array)($u['relay_ids'] ?? [])))),
            'auth_rev' => (string)($u['auth_rev'] ?? ''),
        ];
    }
    return $cache;
}

function websdr_find_user_by_id(string $id): ?array
{
    foreach (websdr_users() as $u) {
        if ($u['id'] === $id) {
            return $u;
        }
    }
    return null;
}

function websdr_find_user_by_username(string $username): ?array
{
    $want = strtolower(trim($username));
    if ($want === '') {
        return null;
    }
    foreach (websdr_users() as $u) {
        if (strtolower($u['username']) === $want) {
            return $u;
        }
    }
    return null;
}

function websdr_user_token_hmac(array $user, string $exp): string
{
    $key = ($user['password_hash'] ?? '')
        . '|' . ($user['auth_rev'] ?? '')
        . '|' . websdr_auth_rev();
    return hash_hmac('sha256', $exp . '|' . ($user['id'] ?? ''), $key);
}

function websdr_legacy_token_hmac(string $exp): string
{
    $key = (defined('WEBSDR_PLAYER_PASSWORD_HASH') ? (string)WEBSDR_PLAYER_PASSWORD_HASH : '')
        . '|' . websdr_auth_rev();
    return hash_hmac('sha256', $exp, $key);
}

function websdr_make_token(?array $user = null): string
{
    $exp = (string)(time() + 12 * 3600);
    if ($user !== null) {
        return $exp . '.' . ($user['id'] ?? '') . '.' . websdr_user_token_hmac($user, $exp);
    }
    $users = websdr_users();
    foreach ($users as $u) {
        if (!empty($u['enabled'])) {
            return $exp . '.' . $u['id'] . '.' . websdr_user_token_hmac($u, $exp);
        }
    }
    return $exp . '.' . websdr_legacy_token_hmac($exp);
}

/**
 * @return array{ok:bool,user:?array}
 */
function websdr_parse_token(?string $t): array
{
    if ($t === null || $t === '') {
        return ['ok' => false, 'user' => null];
    }
    $parts = explode('.', $t);
    $now = time();
    // Multi-User: exp.uid.sig
    if (count($parts) === 3) {
        $exp = (int)$parts[0];
        $uid = (string)$parts[1];
        $sig = (string)$parts[2];
        if ($exp < $now || $exp > $now + 14 * 3600) {
            return ['ok' => false, 'user' => null];
        }
        $user = websdr_find_user_by_id($uid);
        if ($user === null || empty($user['enabled'])) {
            return ['ok' => false, 'user' => null];
        }
        if (!hash_equals(websdr_user_token_hmac($user, (string)$exp), $sig)) {
            return ['ok' => false, 'user' => null];
        }
        return ['ok' => true, 'user' => $user];
    }
    // Legacy: exp.sig
    if (count($parts) === 2) {
        if (!defined('WEBSDR_PLAYER_PASSWORD_HASH') || WEBSDR_PLAYER_PASSWORD_HASH === '') {
            return ['ok' => false, 'user' => null];
        }
        // Wenn Users existieren, Legacy-Token ablehnen
        if (websdr_users()) {
            return ['ok' => false, 'user' => null];
        }
        $exp = (int)$parts[0];
        if ($exp < $now || $exp > $now + 14 * 3600) {
            return ['ok' => false, 'user' => null];
        }
        if (!hash_equals(websdr_legacy_token_hmac((string)$exp), $parts[1])) {
            return ['ok' => false, 'user' => null];
        }
        return ['ok' => true, 'user' => null];
    }
    return ['ok' => false, 'user' => null];
}

function websdr_check_token(?string $t): bool
{
    return websdr_parse_token($t)['ok'] === true;
}

function websdr_token_user(?string $t): ?array
{
    $p = websdr_parse_token($t);
    return $p['ok'] ? $p['user'] : null;
}

/** Parent-Relais-ID (db0xk-in → db0xk). */
function websdr_relay_parent_id(string $relayId): string
{
    $relayId = trim($relayId);
    if (substr($relayId, -3) === '-in') {
        return substr($relayId, 0, -3);
    }
    return $relayId;
}

function websdr_user_allows_relay(?array $user, string $relayId): bool
{
    if ($user === null) {
        // Legacy: alles erlaubt
        return true;
    }
    $parent = websdr_relay_parent_id($relayId);
    $ids = $user['relay_ids'] ?? [];
    if (!$ids) {
        return false;
    }
    return in_array($parent, $ids, true) || in_array($relayId, $ids, true);
}

/**
 * Relais-ID aus media-Pfad (rec/ID/…, live/ID/…).
 */
function websdr_path_relay_id(string $rel): string
{
    if (preg_match('#^(?:rec|live)/([A-Za-z0-9_-]+)/#', $rel, $m)) {
        return $m[1];
    }
    return '';
}
