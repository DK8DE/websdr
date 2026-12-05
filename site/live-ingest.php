<?php
declare(strict_types=1);
/**
 * Live-Ingest für den öffentlichen WebSDR-Player.
 *
 * Der Raspberry Pi pusht ausgehend (HTTPS POST) kurze MP3-Segmente und einen Status;
 * Besucher lesen nur statische Dateien unter live/. Der Pi braucht keinen offenen Port.
 *
 *   POST ?act=push&relay=ID&seq=N&pre=P&pb=B&dur=S&fs=F&sr=R   (HMAC-signiert)   – MP3-Segment
 *   POST ?act=status                                           (HMAC-signiert)   – Status aller Relais
 *   POST ?act=spec                                             (HMAC-signiert)   – HF-Spektrum (Ausschnitte)
 *   GET  ?act=listen&relay=ID                                  (Besucher)        – "ich höre zu" (Heartbeat)
 *   GET  ?act=listen&relay=_spec                               (Besucher)        – Spektrum anfordern
 *
 * Konfiguration: live-auth.php (vom Pi erzeugt, HTTP gesperrt).
 */
require_once __DIR__ . '/security-headers.php';
websdr_security_headers();
header('Access-Control-Allow-Origin: *');
header('Content-Type: application/json; charset=utf-8');

$config = __DIR__ . '/live-auth.php';
if (is_file($config)) {
    require $config;
}

function live_out(int $code, array $data): void {
    http_response_code($code);
    echo json_encode($data, JSON_UNESCAPED_UNICODE);
    exit;
}

if (!defined('WEBSDR_LIVE_ENABLED') || !WEBSDR_LIVE_ENABLED || !defined('WEBSDR_LIVE_SECRET') || WEBSDR_LIVE_SECRET === '') {
    live_out(503, ['ok' => false, 'error' => 'live disabled']);
}

$allowed = array_values(array_filter(explode(',', defined('WEBSDR_LIVE_RELAYS') ? (string)WEBSDR_LIVE_RELAYS : '')));
$keep = defined('WEBSDR_LIVE_KEEP') ? max(4, (int)WEBSDR_LIVE_KEEP) : 12;
$dir = __DIR__ . '/live';
if (!is_dir($dir)) {
    @mkdir($dir, 0755, true);
}

function live_relay(array $allowed): string {
    $r = (string)($_GET['relay'] ?? '');
    if (!preg_match('/^[A-Za-z0-9_-]{1,64}$/', $r) || !in_array($r, $allowed, true)) {
        live_out(400, ['ok' => false, 'error' => 'relay']);
    }
    return $r;
}

function live_write_atomic(string $path, string $data): bool {
    $tmp = $path . '.' . bin2hex(random_bytes(4)) . '.tmp';
    if (file_put_contents($tmp, $data) === false) {
        return false;
    }
    return @rename($tmp, $path);
}

/** HMAC-Prüfung: ts|act|relay|seq|sha256(body) */
function live_verify(string $act, string $relay, string $seq, string $body): void {
    $ts = (int)($_SERVER['HTTP_X_LIVE_TS'] ?? 0);
    $sig = (string)($_SERVER['HTTP_X_LIVE_SIG'] ?? '');
    if ($ts <= 0 || abs(time() - $ts) > 300 || $sig === '') {
        live_out(401, ['ok' => false, 'error' => 'auth']);
    }
    $msg = $ts . '|' . $act . '|' . $relay . '|' . $seq . '|' . hash('sha256', $body);
    $want = hash_hmac('sha256', $msg, (string)WEBSDR_LIVE_SECRET);
    if (!hash_equals($want, $sig)) {
        live_out(401, ['ok' => false, 'error' => 'auth']);
    }
}

/** Site-Token oder freigegebene Embed-Origin (Live). */
function live_viewer_ok(): bool {
    $pa = __DIR__ . '/player-auth.php';
    if (is_file($pa)) {
        require_once $pa;
    }
    require_once __DIR__ . '/player-token.php';
    require_once __DIR__ . '/embed-access.php';
    websdr_load_embed_policy();
    if (!defined('WEBSDR_PLAYER_AUTH_ENABLED') || !WEBSDR_PLAYER_AUTH_ENABLED) {
        return true;
    }
    if (!defined('WEBSDR_PLAYER_PASSWORD_HASH') || WEBSDR_PLAYER_PASSWORD_HASH === '') {
        return false;
    }
    $t = (string)($_GET['auth'] ?? '');
    if ($t === '') {
        $hdr = $_SERVER['HTTP_AUTHORIZATION'] ?? '';
        if (stripos($hdr, 'Bearer ') === 0) {
            $t = trim(substr($hdr, 7));
        }
    }
    if ($t !== '' && websdr_check_token($t)) {
        return true;
    }
    // Live-Embed ohne Login, wenn Live in der Domain-Policy freigegeben ist
    return websdr_embed_any_allows('live');
}

$act = (string)($_GET['act'] ?? '');
$method = $_SERVER['REQUEST_METHOD'] ?? 'GET';

if ($method === 'OPTIONS') {
    header('Access-Control-Allow-Headers: Authorization, Content-Type');
    http_response_code(204);
    exit;
}

if ($act === 'listen') {
    if (!live_viewer_ok()) {
        live_out(401, ['ok' => false, 'error' => 'auth']);
    }
    $relay = (string)($_GET['relay'] ?? '');
    // Spektrum-Anforderung: Pseudo-Relay, kein Kanal nötig
    if ($relay === '_spec') {
        @touch($dir . '/.want-_spec');
        live_out(200, ['ok' => true]);
    }
    $relay = live_relay($allowed);
    @touch($dir . '/.want-' . $relay);
    // noise=1 → Rauschen mithören; noise=0 → Rauschsperre (Flag sofort löschen)
    $nf = $dir . '/.want-noise-' . $relay;
    if (isset($_GET['noise']) && (string)$_GET['noise'] !== '0' && (string)$_GET['noise'] !== '') {
        @touch($nf);
    } else {
        @unlink($nf);
    }
    live_out(200, ['ok' => true]);
}

if ($method !== 'POST') {
    live_out(405, ['ok' => false, 'error' => 'method']);
}

$body = (string)file_get_contents('php://input');
if (strlen($body) > 600000) {
    live_out(413, ['ok' => false, 'error' => 'too large']);
}

if ($act === 'status') {
    live_verify('status', '', '', $body);
    $data = json_decode($body, true);
    if (!is_array($data) || !isset($data['relays']) || !is_array($data['relays'])) {
        live_out(400, ['ok' => false, 'error' => 'json']);
    }
    $clean = [];
    foreach ($data['relays'] as $id => $r) {
        if (!in_array((string)$id, $allowed, true) || !is_array($r)) {
            continue;
        }
        $idStr = (string)$id;
        $kind = substr((string)($r['kind'] ?? ''), 0, 16);
        $parent = substr((string)($r['parent'] ?? ($r['parent_id'] ?? '')), 0, 64);
        // Fallback: db0xk-in → db0xk (falls Push ohne parent kommt)
        if ($parent === '' && substr($idStr, -3) === '-in') {
            $parent = substr($idStr, 0, -3);
        }
        if ($kind === '' && $parent !== '') {
            $kind = 'input';
        }
        $row = [
            'name' => substr((string)($r['name'] ?? $idStr), 0, 80),
            'freq' => (float)($r['freq'] ?? 0),
            'open' => !empty($r['open']),
            'level' => round((float)($r['level'] ?? 0), 4),
            'thr' => round((float)($r['thr'] ?? 0), 4),
            'rec' => !empty($r['rec']),
            'idle' => round((float)($r['idle'] ?? 0), 4),
            'kind' => $kind,
            'parent' => $parent,
        ];
        if (isset($r['ord']) && is_numeric($r['ord'])) {
            $row['ord'] = (int)$r['ord'];
        }
        $clean[$idStr] = $row;
    }
    live_write_atomic($dir . '/status.json', json_encode(
        ['updated' => time(), 'relays' => $clean],
        JSON_UNESCAPED_UNICODE
    ));
    $want = [];
    $noise = [];
    foreach ($allowed as $id) {
        $f = $dir . '/.want-' . $id;
        if (is_file($f) && (time() - (int)@filemtime($f)) <= 25) {
            $want[] = $id;
        }
        $nf = $dir . '/.want-noise-' . $id;
        if (is_file($nf) && (time() - (int)@filemtime($nf)) <= 25) {
            $noise[] = $id;
        }
    }
    $sf = $dir . '/.want-_spec';
    if (is_file($sf) && (time() - (int)@filemtime($sf)) <= 25) {
        $want[] = '_spec';
    }
    live_out(200, ['ok' => true, 'want' => $want, 'noise' => $noise]);
}

if ($act === 'spec') {
    live_verify('spec', '', '', $body);
    $data = json_decode($body, true);
    if (!is_array($data) || !isset($data['rx']) || !is_array($data['rx'])) {
        live_out(400, ['ok' => false, 'error' => 'json']);
    }
    $groups = [];
    foreach ($data['rx'] as $rx) {
        if (!is_array($rx)) {
            continue;
        }
        $chs = [];
        foreach (($rx['ch'] ?? []) as $c) {
            if (!is_array($c)) {
                continue;
            }
            $id = (string)($c['relay'] ?? '');
            if (!in_array($id, $allowed, true)) {
                continue;
            }
            $bins = $c['bins'] ?? [];
            if (!is_array($bins) || count($bins) > 256) {
                continue;
            }
            $clean = [];
            foreach (array_slice($bins, 0, 96) as $b) {
                $clean[] = max(0, min(255, (int)$b));
            }
            if (!$clean) {
                continue;
            }
            $chs[] = [
                'relay' => $id,
                'name' => substr((string)($c['name'] ?? $id), 0, 80),
                'freq' => (float)($c['freq'] ?? 0),
                'bw' => (float)($c['bw'] ?? 0),
                'open' => !empty($c['open']),
                'level' => round((float)($c['level'] ?? 0), 4),
                'bins' => $clean,
            ];
        }
        if (!$chs) {
            continue;
        }
        $groups[] = [
            'id' => substr((string)($rx['id'] ?? ''), 0, 64),
            'label' => substr((string)($rx['label'] ?? $rx['id'] ?? ''), 0, 80),
            'center' => (float)($rx['center'] ?? 0),
            'rate' => (float)($rx['rate'] ?? 0),
            'ch' => $chs,
        ];
    }
    live_write_atomic($dir . '/spec.json', json_encode(
        ['updated' => time(), 'rx' => $groups],
        JSON_UNESCAPED_UNICODE
    ));
    live_out(200, ['ok' => true]);
}

if ($act === 'push') {
    $relay = live_relay($allowed);
    $seq = (string)($_GET['seq'] ?? '');
    if (!preg_match('/^\d{1,12}$/', $seq)) {
        live_out(400, ['ok' => false, 'error' => 'seq']);
    }
    live_verify('push', $relay, $seq, $body);
    if (strlen($body) < 32) {
        live_out(400, ['ok' => false, 'error' => 'empty']);
    }
    $rdir = $dir . '/' . $relay;
    if (!is_dir($rdir)) {
        @mkdir($rdir, 0755, true);
    }
    $n = (int)$seq;
    if (!live_write_atomic($rdir . '/seg-' . $n . '.mp3', $body)) {
        live_out(500, ['ok' => false, 'error' => 'write']);
    }
    $segs = [];
    $idxPath = $rdir . '/index.json';
    $old = is_file($idxPath) ? json_decode((string)@file_get_contents($idxPath), true) : null;
    if (is_array($old) && isset($old['segs']) && is_array($old['segs'])) {
        $segs = $old['segs'];
    }
    $segs[] = [
        's' => $n,
        'pre' => max(0, (int)($_GET['pre'] ?? 0)),
        'pb' => max(0, (int)($_GET['pb'] ?? 0)),
        'dur' => round((float)($_GET['dur'] ?? 1.0), 4),
    ];
    // nur die letzten $keep Segmente behalten, alte Dateien löschen
    usort($segs, static fn($a, $b) => $a['s'] <=> $b['s']);
    while (count($segs) > $keep) {
        $gone = array_shift($segs);
        @unlink($rdir . '/seg-' . (int)$gone['s'] . '.mp3');
    }
    $index = [
        'relay' => $relay,
        'sr' => (int)($_GET['sr'] ?? 16000),
        'frame_s' => round((float)($_GET['fs'] ?? 0.036), 6),
        'updated' => time(),
        'segs' => $segs,
    ];
    live_write_atomic($idxPath, json_encode($index, JSON_UNESCAPED_UNICODE));
    // verwaiste Segmente (z. B. nach Neustart des Pi) aufräumen
    $listed = array_map(static fn($s) => 'seg-' . (int)$s['s'] . '.mp3', $segs);
    foreach (glob($rdir . '/seg-*.mp3') ?: [] as $f) {
        if (!in_array(basename($f), $listed, true) && (time() - (int)@filemtime($f)) > 30) {
            @unlink($f);
        }
    }
    live_out(200, ['ok' => true]);
}

live_out(400, ['ok' => false, 'error' => 'act']);
