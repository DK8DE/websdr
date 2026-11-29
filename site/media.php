<?php
declare(strict_types=1);
/**
 * Geschützte Auslieferung von data/ und rec/ (Dateisystem).
 * Auth: HMAC-Token (?auth= / Bearer) – kein Cookie nötig.
 * HTTP Range für <audio>.
 */
header('X-Content-Type-Options: nosniff');

$config = __DIR__ . '/player-auth.php';
if (is_file($config)) {
    require $config;
}

$enabled = defined('WEBSDR_PLAYER_AUTH_ENABLED') && WEBSDR_PLAYER_AUTH_ENABLED
    && defined('WEBSDR_PLAYER_PASSWORD_HASH') && WEBSDR_PLAYER_PASSWORD_HASH !== '';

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

if ($enabled) {
    $tok = (string)($_GET['auth'] ?? '');
    if ($tok === '') {
        $hdr = $_SERVER['HTTP_AUTHORIZATION'] ?? '';
        if (stripos($hdr, 'Bearer ') === 0) {
            $tok = trim(substr($hdr, 7));
        }
    }
    if (!websdr_check_token($tok)) {
        http_response_code(401);
        header('Content-Type: application/json; charset=utf-8');
        header('Cache-Control: no-store');
        echo json_encode(['ok' => false, 'error' => 'auth'], JSON_UNESCAPED_UNICODE);
        exit;
    }
}

$rel = (string)($_GET['f'] ?? '');
$rel = str_replace('\\', '/', $rel);
$rel = ltrim($rel, '/');
if ($rel === '' || strpos($rel, '..') !== false || strpos($rel, "\0") !== false) {
    http_response_code(400);
    exit;
}
if (!preg_match('#^(data|rec|live)/[A-Za-z0-9._/-]+$#', $rel)) {
    http_response_code(400);
    exit;
}
if (!preg_match('/\.(json|mp3|wav|ogg)$/i', $rel)) {
    http_response_code(403);
    exit;
}

$base = realpath(__DIR__);
$path = realpath(__DIR__ . '/' . $rel);
$prefix = ($base !== false) ? ($base . DIRECTORY_SEPARATOR) : '';
if ($base === false || $path === false || $prefix === '' || strpos($path, $prefix) !== 0) {
    http_response_code(404);
    exit;
}
if (!is_file($path) || !is_readable($path)) {
    http_response_code(404);
    exit;
}

$ext = strtolower(pathinfo($path, PATHINFO_EXTENSION));
$mimes = [
    'mp3' => 'audio/mpeg',
    'wav' => 'audio/wav',
    'ogg' => 'audio/ogg',
    'json' => 'application/json; charset=utf-8',
];
$mime = $mimes[$ext] ?? 'application/octet-stream';
$size = filesize($path);
if ($size === false) {
    http_response_code(500);
    exit;
}

$start = 0;
$end = $size - 1;
$httpRange = $_SERVER['HTTP_RANGE'] ?? '';
if ($httpRange !== '' && preg_match('/bytes=(\d*)-(\d*)/', $httpRange, $m)) {
    if ($m[1] !== '') {
        $start = (int)$m[1];
    }
    if ($m[2] !== '') {
        $end = (int)$m[2];
    }
    if ($start > $end || $start >= $size) {
        http_response_code(416);
        header("Content-Range: bytes */{$size}");
        exit;
    }
    if ($end >= $size) {
        $end = $size - 1;
    }
    http_response_code(206);
    header("Content-Range: bytes {$start}-{$end}/{$size}");
}

$length = $end - $start + 1;
header('Accept-Ranges: bytes');
header('Content-Type: ' . $mime);
header('Content-Length: ' . $length);
if ($ext === 'json' || strpos($rel, 'live/') === 0) {
    header('Cache-Control: no-store');
} else {
    header('Cache-Control: private, max-age=3600');
}

$fp = fopen($path, 'rb');
if ($fp === false) {
    http_response_code(500);
    exit;
}
if ($start > 0) {
    fseek($fp, $start);
}
$left = $length;
while ($left > 0 && !feof($fp)) {
    $chunk = fread($fp, min(8192, $left));
    if ($chunk === false || $chunk === '') {
        break;
    }
    echo $chunk;
    $left -= strlen($chunk);
}
fclose($fp);
