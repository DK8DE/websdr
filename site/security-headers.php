<?php
declare(strict_types=1);
/**
 * Gemeinsame Sicherheits-Header für den WebSDR-Player.
 * Kein X-Frame-Options / frame-ancestors – Embeds auf fremden Seiten bleiben möglich.
 */
function websdr_security_headers(): void
{
    if (headers_sent()) {
        return;
    }
    // Zwischenspeicherung geschützter Audiodaten / Player-Seiten verhindern.
    header('Cache-Control: private, no-store, max-age=0');
    header('Pragma: no-cache');
    header('Expires: 0');
    // Automatische Interpretation anderer Dateitypen verhindern.
    header('X-Content-Type-Options: nosniff');
    // Keine vertraulichen URLs weitergeben.
    header('Referrer-Policy: no-referrer');
}
