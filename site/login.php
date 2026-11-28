<?php
declare(strict_types=1);
/**
 * Online-Player Login / Logout / Status.
 * Auth per HMAC-Token (kein Cookie nötig – funktioniert ohne Cookie-Zustimmung).
 */
header('Content-Type: application/json; charset=utf-8');
header('Cache-Control: no-store');
header('X-Content-Type-Options: nosniff');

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

/** Token = expiry.hmac(expiry, password_hash) – serverlos prüfbar. */
function websdr_make_token(): string {
    $exp = time() + 12 * 3600;
    $sig = hash_hmac('sha256', (string)$exp, WEBSDR_PLAYER_PASSWORD_HASH);
    return $exp . '.' . $sig;
}

function websdr_check_token(?string $t): bool {
    if ($t === null || $t === '' || !defined('WEBSDR_PLAYER_PASSWORD_HASH') || WEBSDR_PLAYER_PASSWORD_HASH === '') {
        return false;
    }
    $parts = explode('.', $t, 2);
    if (count($parts) !== 2) {
        return false;
    }
    $exp = (int)$parts[0];
    $now = time();
    if ($exp < $now || $exp > $now + 14 * 3600) {
        return false;
    }
    $sig = hash_hmac('sha256', (string)$exp, WEBSDR_PLAYER_PASSWORD_HASH);
    return hash_equals($sig, $parts[1]);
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
    $raw = file_get_contents('php://input') ?: '';
    $data = json_decode($raw, true);
    if (!is_array($data)) {
        $data = $_POST;
    }
    $password = (string)($data['password'] ?? '');
    if ($password === '' || !websdr_verify_password($password, WEBSDR_PLAYER_PASSWORD_HASH)) {
        fail(403, 'bad_password');
    }
    $token = websdr_make_token();
    ok(['authed' => true, 'enabled' => true, 'token' => $token]);
}

fail(400, 'action');
