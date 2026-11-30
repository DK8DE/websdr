<?php
declare(strict_types=1);
/**
 * Online-Player Login / Logout / Status.
 * Auth per HMAC-Token (kein Cookie nötig – funktioniert ohne Cookie-Zustimmung).
 * Rate-Limit konfigurierbar (WEBSDR_PLAYER_LOGIN_MAX / _WINDOW).
 */
require_once __DIR__ . '/security-headers.php';
websdr_security_headers();
header('Content-Type: application/json; charset=utf-8');

function fail(int $code, string $msg): void {
    http_response_code($code);
    echo json_encode(['ok' => false, 'error' => $msg], JSON_UNESCAPED_UNICODE);
    exit;
}

function ok(array $extra = []): void {
    echo json_encode(array_merge(['ok' => true], $extra), JSON_UNESCAPED_UNICODE);
    exit;
}

$config = __DIR__ . '/player-auth.php';
if (!is_file($config)) {
    fail(503, 'not_configured');
}
require $config;
require_once __DIR__ . '/player-token.php';

$enabled = defined('WEBSDR_PLAYER_AUTH_ENABLED') && WEBSDR_PLAYER_AUTH_ENABLED
    && defined('WEBSDR_PLAYER_PASSWORD_HASH') && WEBSDR_PLAYER_PASSWORD_HASH !== '';

function websdr_verify_password(string $password, string $stored): bool {
    $parts = explode('$', $stored);
    if (count($parts) !== 4 || $parts[0] !== 'pbkdf2-sha256') {
        return false;
    }
    $iter = (int)$parts[1];
    if ($iter < 10000) {
        return false;
    }
    $salt = @hex2bin($parts[2]);
    if ($salt === false || $salt === '') {
        return false;
    }
    $want = $parts[3];
    $got = hash_pbkdf2('sha256', $password, $salt, $iter, 0, false);
    return hash_equals($want, $got);
}

function websdr_request_token(): string {
    $hdr = $_SERVER['HTTP_AUTHORIZATION'] ?? '';
    if (stripos($hdr, 'Bearer ') === 0) {
        return trim(substr($hdr, 7));
    }
    $raw = file_get_contents('php://input') ?: '';
    $data = json_decode($raw, true);
    if (is_array($data) && isset($data['token'])) {
        return (string)$data['token'];
    }
    return (string)($_GET['auth'] ?? $_POST['auth'] ?? $_POST['token'] ?? '');
}

function websdr_client_ip(): string {
    $ip = (string)($_SERVER['REMOTE_ADDR'] ?? '0.0.0.0');
    return preg_match('/^[0-9a-fA-F:.]+$/', $ip) ? $ip : '0.0.0.0';
}

function websdr_rate_path(): string {
    return __DIR__ . '/.login-rate.json';
}

function websdr_rate_load(): array {
    $path = websdr_rate_path();
    if (!is_file($path)) {
        return [];
    }
    $data = json_decode((string)@file_get_contents($path), true);
    return is_array($data) ? $data : [];
}

function websdr_rate_save(array $data): void {
    $path = websdr_rate_path();
    $tmp = $path . '.tmp';
    @file_put_contents($tmp, json_encode($data, JSON_UNESCAPED_UNICODE), LOCK_EX);
    @rename($tmp, $path);
}

/** @return array{ok:bool,wait?:int,left?:int} */
function websdr_rate_check(): array {
    $max = defined('WEBSDR_PLAYER_LOGIN_MAX') ? max(1, (int)WEBSDR_PLAYER_LOGIN_MAX) : 5;
    $window = defined('WEBSDR_PLAYER_LOGIN_WINDOW') ? max(60, (int)WEBSDR_PLAYER_LOGIN_WINDOW) : 900;
    $now = time();
    $key = hash('sha256', websdr_client_ip() . '|' . websdr_auth_rev());
    $all = websdr_rate_load();
    $row = is_array($all[$key] ?? null) ? $all[$key] : ['fails' => [], 'locked_until' => 0];
    $locked = (int)($row['locked_until'] ?? 0);
    if ($locked > $now) {
        return ['ok' => false, 'wait' => $locked - $now];
    }
    $fails = [];
    foreach ((array)($row['fails'] ?? []) as $ts) {
        $t = (int)$ts;
        if ($t >= $now - $window) {
            $fails[] = $t;
        }
    }
    $row['fails'] = $fails;
    $all[$key] = $row;
    // alte IPs aufräumen
    foreach ($all as $k => $r) {
        if (!is_array($r)) {
            unset($all[$k]);
            continue;
        }
        $lu = (int)($r['locked_until'] ?? 0);
        $fs = array_filter((array)($r['fails'] ?? []), static fn($t) => (int)$t >= $now - $window);
        if ($lu <= $now && !$fs) {
            unset($all[$k]);
        }
    }
    websdr_rate_save($all);
    if (count($fails) >= $max) {
        return ['ok' => false, 'wait' => $window];
    }
    return ['ok' => true, 'left' => $max - count($fails)];
}

function websdr_rate_fail(): void {
    $max = defined('WEBSDR_PLAYER_LOGIN_MAX') ? max(1, (int)WEBSDR_PLAYER_LOGIN_MAX) : 5;
    $window = defined('WEBSDR_PLAYER_LOGIN_WINDOW') ? max(60, (int)WEBSDR_PLAYER_LOGIN_WINDOW) : 900;
    $now = time();
    $key = hash('sha256', websdr_client_ip() . '|' . websdr_auth_rev());
    $all = websdr_rate_load();
    $row = is_array($all[$key] ?? null) ? $all[$key] : ['fails' => [], 'locked_until' => 0];
    $fails = [];
    foreach ((array)($row['fails'] ?? []) as $ts) {
        $t = (int)$ts;
        if ($t >= $now - $window) {
            $fails[] = $t;
        }
    }
    $fails[] = $now;
    $row['fails'] = $fails;
    if (count($fails) >= $max) {
        $row['locked_until'] = $now + $window;
    }
    $all[$key] = $row;
    websdr_rate_save($all);
}

function websdr_rate_clear(): void {
    $key = hash('sha256', websdr_client_ip() . '|' . websdr_auth_rev());
    $all = websdr_rate_load();
    if (isset($all[$key])) {
        unset($all[$key]);
        websdr_rate_save($all);
    }
}

$action = strtolower(trim((string)($_GET['action'] ?? $_POST['action'] ?? '')));
if ($action === '' && $_SERVER['REQUEST_METHOD'] === 'GET') {
    $action = 'status';
}

if ($action === 'status') {
    $tok = websdr_request_token();
    $authed = !$enabled || websdr_check_token($tok);
    ok([
        'enabled' => $enabled,
        'authed' => $authed,
        'cookie_free' => true,
    ]);
}

if ($action === 'logout') {
    // Client löscht Token; serverlos nichts zu tun
    ok(['authed' => false, 'enabled' => $enabled, 'token' => '']);
}

if ($action === 'login') {
    if ($_SERVER['REQUEST_METHOD'] !== 'POST') {
        fail(405, 'method');
    }
    if (!$enabled) {
        ok(['authed' => true, 'enabled' => false, 'token' => '']);
    }
    $rate = websdr_rate_check();
    if (!$rate['ok']) {
        $wait = (int)($rate['wait'] ?? 60);
        header('Retry-After: ' . max(1, $wait));
        fail(429, 'locked');
    }
    $raw = file_get_contents('php://input') ?: '';
    $data = json_decode($raw, true);
    if (!is_array($data)) {
        $data = $_POST;
    }
    $password = (string)($data['password'] ?? '');
    if ($password === '' || !websdr_verify_password($password, WEBSDR_PLAYER_PASSWORD_HASH)) {
        websdr_rate_fail();
        fail(403, 'bad_password');
    }
    websdr_rate_clear();
    $token = websdr_make_token();
    ok(['authed' => true, 'enabled' => true, 'token' => $token]);
}

fail(400, 'action');
