<?php
declare(strict_types=1);
/**
 * Online-Player Login / Logout / Status (Session-Cookie).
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

session_name('WEBSDR_PLAYER');
session_set_cookie_params([
    'lifetime' => 0,
    'path' => '/',
    'secure' => (!empty($_SERVER['HTTPS']) && $_SERVER['HTTPS'] !== 'off'),
    'httponly' => true,
    'samesite' => 'Lax',
]);
session_start();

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

$action = strtolower(trim((string)($_GET['action'] ?? $_POST['action'] ?? '')));
if ($action === '' && $_SERVER['REQUEST_METHOD'] === 'GET') {
    $action = 'status';
}

if ($action === 'status') {
    ok([
        'enabled' => $enabled,
        'authed' => !$enabled || !empty($_SESSION['websdr_player_ok']),
    ]);
}

if ($action === 'logout') {
    $_SESSION = [];
    if (ini_get('session.use_cookies')) {
        $p = session_get_cookie_params();
        setcookie(session_name(), '', time() - 42000, $p['path'], $p['domain'] ?? '', $p['secure'], $p['httponly']);
    }
    session_destroy();
    ok(['authed' => false, 'enabled' => $enabled]);
}

if ($action === 'login') {
    if ($_SERVER['REQUEST_METHOD'] !== 'POST') {
        fail(405, 'method');
    }
    if (!$enabled) {
        ok(['authed' => true, 'enabled' => false]);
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
    session_regenerate_id(true);
    $_SESSION['websdr_player_ok'] = true;
    ok(['authed' => true, 'enabled' => true]);
}

fail(400, 'action');
