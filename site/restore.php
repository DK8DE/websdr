<?php
declare(strict_types=1);
/**
 * WebSDR Tages-Wiederherstellung – gehärtetes Drop-Skript.
 * Config: restore-config.php (vom Pi generiert).
 */
require_once __DIR__ . '/security-headers.php';
websdr_security_headers();
header('Content-Type: application/json; charset=utf-8');

function fail(int $code, string $msg): void {
    http_response_code($code);
    echo json_encode(['ok' => false, 'error' => $msg], JSON_UNESCAPED_UNICODE);
    exit;
}

$config = __DIR__ . '/restore-config.php';
if (!is_file($config)) {
    fail(503, 'not_configured');
}
require $config;
require_once __DIR__ . '/player-token.php';

$authCfg = __DIR__ . '/player-auth.php';
if (is_file($authCfg)) {
    require $authCfg;
}

if ($_SERVER['REQUEST_METHOD'] !== 'POST') {
    fail(405, 'method');
}
if (!defined('WEBSDR_RESTORE_ENABLED') || !WEBSDR_RESTORE_ENABLED) {
    fail(403, 'disabled');
}
if (
    defined('WEBSDR_PLAYER_AUTH_ENABLED') && WEBSDR_PLAYER_AUTH_ENABLED
    && defined('WEBSDR_PLAYER_PASSWORD_HASH') && WEBSDR_PLAYER_PASSWORD_HASH !== ''
) {
    $auth = (string)($_GET['auth'] ?? $_POST['auth'] ?? '');
    if ($auth === '') {
        $hdr = $_SERVER['HTTP_AUTHORIZATION'] ?? '';
        if (stripos($hdr, 'Bearer ') === 0) {
            $auth = trim(substr($hdr, 7));
        }
    }
    if ($auth === '') {
        $rawAuth = file_get_contents('php://input') ?: '';
        $jsonAuth = json_decode($rawAuth, true);
        if (is_array($jsonAuth) && isset($jsonAuth['auth'])) {
            $auth = (string)$jsonAuth['auth'];
        }
    }
    if (!websdr_check_token($auth)) {
        fail(401, 'auth');
    }
}
if (!defined('WEBSDR_RESTORE_TOKEN') || WEBSDR_RESTORE_TOKEN === '') {
    fail(503, 'not_configured');
}

$origin = $_SERVER['HTTP_ORIGIN'] ?? '';
$referer = $_SERVER['HTTP_REFERER'] ?? '';
// lockere Origin-Hilfe: gleiche Host-Familie; Token bleibt maßgeblich
if ($origin !== '' && defined('WEBSDR_RESTORE_ORIGIN') && WEBSDR_RESTORE_ORIGIN !== '') {
    $allowed = WEBSDR_RESTORE_ORIGIN;
    if (stripos($origin, $allowed) !== 0 && $origin !== $allowed) {
        // Referer-Fallback
        if ($referer === '' || stripos($referer, $allowed) !== 0) {
            fail(403, 'origin');
        }
    }
}

$raw = file_get_contents('php://input') ?: '';
if (strlen($raw) > 4000) {
    fail(413, 'too_large');
}
$data = json_decode($raw, true);
if (!is_array($data)) {
    $data = $_POST;
}
$relay = strtolower(trim((string)($data['relay'] ?? '')));
$day = trim((string)($data['day'] ?? ''));
if (!preg_match('/^[a-z0-9_][a-z0-9_-]{0,31}$/', $relay) || !preg_match('/^\d{4}-\d{2}-\d{2}$/', $day)) {
    fail(400, 'invalid');
}
$today = gmdate('Y-m-d');
if ($day > $today) {
    fail(400, 'future');
}
$archiveMeta = __DIR__ . '/data/archive_days.json';
if (!is_file($archiveMeta)) {
    fail(503, 'archive_meta');
}
$archRaw = file_get_contents($archiveMeta);
$arch = json_decode($archRaw ?: '{}', true);
$daysByRelay = is_array($arch) ? ($arch['days'] ?? null) : null;
$relayDays = (is_array($daysByRelay) && isset($daysByRelay[$relay]) && is_array($daysByRelay[$relay]))
    ? $daysByRelay[$relay]
    : null;
if ($relayDays === null || !in_array($day, array_map('strval', $relayDays), true)) {
    fail(404, 'not_found');
}

$ip = $_SERVER['REMOTE_ADDR'] ?? '0.0.0.0';
$ipHash = hash_hmac('sha256', $ip, WEBSDR_RESTORE_TOKEN);

$inbox = defined('WEBSDR_RESTORE_INBOX') ? WEBSDR_RESTORE_INBOX : (__DIR__ . '/inbox');
$quotaFile = defined('WEBSDR_RESTORE_QUOTA') ? WEBSDR_RESTORE_QUOTA : ($inbox . '/quota.json');
$maxIp = defined('WEBSDR_RESTORE_MAX_PER_IP') ? (int)WEBSDR_RESTORE_MAX_PER_IP : 7;

if (!is_dir($inbox) && !@mkdir($inbox, 0750, true)) {
    fail(500, 'inbox');
}

$quota = [];
if (is_file($quotaFile)) {
    $qraw = file_get_contents($quotaFile);
    $quota = json_decode($qraw ?: '{}', true);
    if (!is_array($quota)) {
        $quota = [];
    }
}
$counts = $quota['ips'] ?? [];
if (!is_array($counts)) {
    $counts = [];
}
$n = (int)($counts[$ipHash] ?? 0);
if ($n >= $maxIp) {
    fail(429, 'limit');
}

$lastMap = $quota['last'] ?? [];
if (!is_array($lastMap)) {
    $lastMap = [];
}
$last = (int)($lastMap[$ipHash] ?? 0);
$now = time();
if ($last && ($now - $last) < 60) {
    fail(429, 'rate');
}

// Idempotenz: gleicher Tag schon in Inbox?
foreach (glob($inbox . '/restore-*.json') ?: [] as $existing) {
    $ej = json_decode((string)file_get_contents($existing), true);
    if (is_array($ej) && ($ej['relay'] ?? '') === $relay && ($ej['day'] ?? '') === $day) {
        echo json_encode(['ok' => true, 'message' => 'queued', 'hint_minutes' => true, 'duplicate' => true], JSON_UNESCAPED_UNICODE);
        exit;
    }
}

$id = bin2hex(random_bytes(8));
$job = [
    'relay' => $relay,
    'day' => $day,
    'ip_hash' => $ipHash,
    'created_at' => gmdate('Y-m-d\TH:i:s\Z'),
    'token_ok' => true,
];
$tmp = $inbox . '/.' . $id . '.tmp';
$file = $inbox . '/restore-' . $id . '.json';
if (file_put_contents($tmp, json_encode($job, JSON_UNESCAPED_UNICODE), LOCK_EX) === false) {
    fail(500, 'write');
}
if (!@rename($tmp, $file)) {
    @unlink($tmp);
    fail(500, 'write');
}

$counts[$ipHash] = $n + 1;
$quota['ips'] = $counts;
$lastMap[$ipHash] = $now;
$quota['last'] = $lastMap;
$qtmp = $quotaFile . '.tmp';
file_put_contents($qtmp, json_encode($quota, JSON_UNESCAPED_UNICODE | JSON_PRETTY_PRINT), LOCK_EX);
@rename($qtmp, $quotaFile);

echo json_encode([
    'ok' => true,
    'message' => 'queued',
    'hint_minutes' => true,
], JSON_UNESCAPED_UNICODE);
