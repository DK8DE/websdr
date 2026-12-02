<?php
declare(strict_types=1);
/**
 * Online-Transkript-Suche über data/transcripts-search.sqlite (FTS5).
 * Auth wie media.php (HMAC-Token), nur SELECT.
 */
require_once __DIR__ . '/security-headers.php';
websdr_security_headers();
header('Access-Control-Allow-Origin: *');
header('Access-Control-Allow-Headers: Authorization, Content-Type');
header('Content-Type: application/json; charset=utf-8');
header('Cache-Control: private, no-store, max-age=0');
if (($_SERVER['REQUEST_METHOD'] ?? '') === 'OPTIONS') {
    http_response_code(204);
    exit;
}

$config = __DIR__ . '/player-auth.php';
if (is_file($config)) {
    require $config;
}
require_once __DIR__ . '/player-token.php';

$enabled = defined('WEBSDR_PLAYER_AUTH_ENABLED') && WEBSDR_PLAYER_AUTH_ENABLED
    && defined('WEBSDR_PLAYER_PASSWORD_HASH') && WEBSDR_PLAYER_PASSWORD_HASH !== '';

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
        echo json_encode(['ok' => false, 'error' => 'auth'], JSON_UNESCAPED_UNICODE);
        exit;
    }
}

if (!extension_loaded('pdo_sqlite')) {
    http_response_code(503);
    echo json_encode(['ok' => false, 'error' => 'pdo_sqlite'], JSON_UNESCAPED_UNICODE);
    exit;
}

$q = trim((string)($_GET['q'] ?? ''));
$from = substr(trim((string)($_GET['from'] ?? '')), 0, 10);
$to = substr(trim((string)($_GET['to'] ?? '')), 0, 10);
$limit = (int)($_GET['limit'] ?? 50);
if ($limit < 1) {
    $limit = 50;
}
if ($limit > 200) {
    $limit = 200;
}

function websdr_fts_match(string $raw): string
{
    $buf = '';
    $len = strlen($raw);
    for ($i = 0; $i < $len; $i++) {
        $ch = $raw[$i];
        if (preg_match('/[A-Za-z0-9_\\-\\.@\\/]/u', $ch) || ctype_byte($ch) > 127) {
            $buf .= $ch;
        } elseif (ctype_space($ch)) {
            $buf .= ' ';
        }
    }
    $parts = preg_split('/\\s+/', trim($buf), -1, PREG_SPLIT_NO_EMPTY) ?: [];
    if (!$parts) {
        return '';
    }
    $out = [];
    $n = count($parts);
    for ($i = 0; $i < $n; $i++) {
        $token = str_replace('"', '', $parts[$i]);
        if ($token === '') {
            continue;
        }
        if ($i === $n - 1 && strlen($token) >= 2) {
            $out[] = '"' . $token . '"*';
        } else {
            $out[] = '"' . $token . '"';
        }
    }
    return implode(' AND ', $out);
}

$match = websdr_fts_match($q);
if ($match === '') {
    echo json_encode(['ok' => true, 'q' => $q, 'hits' => [], 'count' => 0], JSON_UNESCAPED_UNICODE);
    exit;
}

$dbPath = realpath(__DIR__ . '/data/transcripts-search.sqlite');
$base = realpath(__DIR__);
if ($dbPath === false || $base === false || strpos($dbPath, $base . DIRECTORY_SEPARATOR) !== 0) {
    http_response_code(404);
    echo json_encode(['ok' => false, 'error' => 'db_missing'], JSON_UNESCAPED_UNICODE);
    exit;
}

try {
    $pdo = new PDO('sqlite:' . $dbPath, null, null, [
        PDO::ATTR_ERRMODE => PDO::ERRMODE_EXCEPTION,
        PDO::ATTR_DEFAULT_FETCH_MODE => PDO::FETCH_ASSOC,
    ]);
    $pdo->exec('PRAGMA query_only=ON');
} catch (Throwable $e) {
    http_response_code(500);
    echo json_encode(['ok' => false, 'error' => 'db_open'], JSON_UNESCAPED_UNICODE);
    exit;
}

$sql = 'SELECT h.stem, h.relay, h.day, h.start_utc, h.duration_s, h.mp3, h.relay_name, h.text_snip, h.text
        FROM hits h
        WHERE h.stem IN (SELECT stem FROM hits_fts WHERE hits_fts MATCH :match)';
$params = [':match' => $match];
if ($from !== '') {
    $sql .= ' AND h.day >= :dfrom';
    $params[':dfrom'] = $from;
}
if ($to !== '') {
    $sql .= ' AND h.day <= :dto';
    $params[':dto'] = $to;
}
$sql .= ' ORDER BY h.start_utc DESC LIMIT ' . (int)$limit;

try {
    $stmt = $pdo->prepare($sql);
    $stmt->execute($params);
    $rows = $stmt->fetchAll();
} catch (Throwable $e) {
    http_response_code(500);
    echo json_encode(['ok' => false, 'error' => 'query'], JSON_UNESCAPED_UNICODE);
    exit;
}

$hits = [];
foreach ($rows as $r) {
    $relay = (string)($r['relay'] ?? '');
    $day = (string)($r['day'] ?? '');
    $mp3 = (string)($r['mp3'] ?? '');
    if ($mp3 === '') {
        $mp3 = ($r['stem'] ?? '') . '.mp3';
    }
    $recDir = 'rec/' . $relay . '/' . $day;
    $hits[] = [
        'stem' => (string)($r['stem'] ?? ''),
        'id' => (string)($r['stem'] ?? ''),
        'relay_id' => $relay,
        'relay_name' => (string)(($r['relay_name'] ?? '') !== '' ? $r['relay_name'] : $relay),
        'day' => $day,
        'start_utc' => (string)($r['start_utc'] ?? ''),
        'duration_s' => (float)($r['duration_s'] ?? 0),
        'mp3' => $mp3,
        'mp3_url' => $recDir . '/' . $mp3,
        'text_snip' => (string)($r['text_snip'] ?? ''),
        'text' => (string)($r['text'] ?? ''),
    ];
}

echo json_encode([
    'ok' => true,
    'q' => $q,
    'hits' => $hits,
    'count' => count($hits),
], JSON_UNESCAPED_UNICODE);
