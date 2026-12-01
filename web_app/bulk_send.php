<?php
declare(strict_types=1);

/**
 * bulk_send.php
 *
 * Reads a CSV with columns: category,anonymous_message
 * Sends each message to a target author on behalf of a fixed sender.
 *
 * Usage:
 *   php bulk_send.php [file.csv] [--dry-run]
 *
 * .env keys honored (all optional):
 *   SERVER_URL    default: http://127.0.0.1/server.php
 *   AUTHOR        default: markup
 *   SENDER_EMAIL  default: kensntems@gmail.com
 *   SENDER_NAME   default: kensntems
 *   DELAY_MS      default: 350   (pause between sends; keep under rate limit)
 *   RETRY_COUNT   default: 2     (extra attempts per failed message on 5xx/network)
 *   RETRY_DELAY_MS default: 1500
 */

// ============================================================
// ENV
// ============================================================
function loadEnv(string $path): void {
    if (!is_readable($path)) return;
    foreach (file($path, FILE_IGNORE_NEW_LINES | FILE_SKIP_EMPTY_LINES) as $line) {
        $line = trim($line);
        if ($line === '' || str_starts_with($line, '#')) continue;
        [$k, $v] = array_pad(explode('=', $line, 2), 2, '');
        $k = trim($k);
        $v = trim($v, " \t\"'");
        if ($k !== '' && getenv($k) === false) {
            putenv("$k=$v");
            $_ENV[$k] = $v;
        }
    }
}
loadEnv(__DIR__ . '/.env');

$SERVER_URL     = getenv('SERVER_URL')     ?: 'http://localhost/safedeal/anonymous/web_app/server.php';
$AUTHOR         = getenv('AUTHOR')         ?: 'markup';
$SENDER_EMAIL   = getenv('SENDER_EMAIL')   ?: 'kensntems@gmail.com';
$SENDER_NAME    = getenv('SENDER_NAME')    ?: 'kensntems';
$DELAY_MS       = (int)(getenv('DELAY_MS')       ?: 350);
$RETRY_COUNT    = (int)(getenv('RETRY_COUNT')    ?: 2);
$RETRY_DELAY_MS = (int)(getenv('RETRY_DELAY_MS') ?: 1500);

// ============================================================
// CLI ARGS
// ============================================================
$args    = array_slice($argv, 1);
$dryRun  = in_array('--dry-run', $args, true);
$args    = array_values(array_filter($args, fn($a) => $a !== '--dry-run'));
$csvPath = $args[0] ?? (__DIR__ . '/messages.csv');

if (!is_readable($csvPath)) {
    fwrite(STDERR, "CSV not found: {$csvPath}\n");
    exit(1);
}

echo "╭─ bulk_send ───────────────────────────────────────────\n";
echo "│ server : {$SERVER_URL}\n";
echo "│ author : @{$AUTHOR}\n";
echo "│ sender : @{$SENDER_NAME} <{$SENDER_EMAIL}>\n";
echo "│ csv    : {$csvPath}\n";
echo "│ mode   : " . ($dryRun ? "DRY RUN (no messages will be sent)" : "LIVE") . "\n";
echo "╰───────────────────────────────────────────────────────\n\n";

// ============================================================
// HTTP HELPERS
// ============================================================
function httpRequest(string $method, string $url, ?array $payload = null): array {
    $header = "Accept: application/json\r\n";
    $content = '';
    if ($payload !== null) {
        $header .= "Content-Type: application/json\r\n";
        $content = json_encode($payload, JSON_UNESCAPED_UNICODE | JSON_UNESCAPED_SLASHES);
    }
    $ctx = stream_context_create([
        'http' => [
            'method'        => $method,
            'header'        => $header,
            'content'       => $content,
            'timeout'       => 20,
            'ignore_errors' => true,
        ],
    ]);
    $raw = @file_get_contents($url, false, $ctx);

    if ($raw === false) {
        return ['ok' => false, 'error' => 'network error', '_http' => 0, '_raw' => null];
    }

    $code = 0;
    if (!empty($http_response_header)) {
        foreach ($http_response_header as $h) {
            if (preg_match('#^HTTP/\S+\s+(\d{3})#', $h, $m)) {
                $code = (int)$m[1];
            }
        }
    }

    $data = json_decode($raw, true);
    if (!is_array($data)) {
        fwrite(STDERR, "  ⚠ non-JSON from {$method} {$url} (HTTP {$code}):\n");
        fwrite(STDERR, "    " . str_replace("\n", "\n    ", substr($raw, 0, 600)) . "\n");
        return [
            'ok'    => false,
            'error' => 'non-JSON response',
            '_http' => $code,
            '_raw'  => substr($raw, 0, 600),
        ];
    }

    $data['_http'] = $code;
    return $data;
}

function getJson(string $url): array {
    return httpRequest('GET', $url);
}
function postJson(string $url, array $payload): array {
    return httpRequest('POST', $url, $payload);
}

// ============================================================
// SENDER RESOLUTION
// ============================================================
function resolveSender(string $serverUrl, string $email, string $name): array {
    echo "→ Resolving sender @{$name} ({$email})…\n";

    // 1) Try register. It is idempotent on the server, so this also handles
    //    the "user already exists" case by returning the existing row.
    $reg = postJson("{$serverUrl}?action=register", [
        'email'    => $email,
        'username' => $name,
    ]);

    if (($reg['ok'] ?? false) === true && !empty($reg['userid'])) {
        echo "  ✓ sender id: {$reg['userid']}\n\n";
        return $reg;
    }

    $why = $reg['error'] ?? ($reg['_raw'] ?? 'unknown');
    echo "  · register returned: {$why}\n";
    echo "  · falling back to lookup…\n";

    // 2) Look up by email.
    $lookup = getJson("{$serverUrl}?action=user_lookup&email=" . urlencode($email));
    if (($lookup['ok'] ?? false) === true && ($lookup['exists'] ?? false) === true) {
        echo "  ✓ user exists (by email), sender id: {$lookup['userid']}\n\n";
        return $lookup;
    }
    // echo "  · no user found by email ({$lookup['error'] ?? 'not found'})\n";
    $lookupError = $lookup['error'] ?? 'not found';
    echo "  · no user found by email ({$lookupError})\n";

    // 3) Look up by username (covers users whose email differs from SENDER_EMAIL).
    $lookup2 = getJson("{$serverUrl}?action=user_lookup&username=" . urlencode($name));
    if (($lookup2['ok'] ?? false) === true && ($lookup2['exists'] ?? false) === true) {
        echo "  ✓ user exists (by username), sender id: {$lookup2['userid']}\n\n";
        return $lookup2;
    }
    // echo "  · no user found by username ({$lookup2['error'] ?? 'not found'})\n";
    $lookup2Error = $lookup2['error'] ?? 'not found';
    echo "  · no user found by username ({$lookup2Error})\n";

    fwrite(STDERR, "\n✗ Could not resolve sender. Register failed and lookup found nothing.\n");
    fwrite(STDERR, "  register: " . ($reg['error'] ?? 'unknown') . "\n");
    fwrite(STDERR, "  lookup email: " . ($lookup['error'] ?? 'not found') . "\n");
    fwrite(STDERR, "  lookup username: " . ($lookup2['error'] ?? 'not found') . "\n");
    exit(1);
}

// ============================================================
// SUBMIT WITH RETRY
// ============================================================
function submitMessage(
    string $serverUrl,
    string $author,
    string $senderEmail,
    string $senderId,
    string $message,
    int $retryCount,
    int $retryDelayMs
): array {
    $payload = [
        'message'         => $message,
        'author_username' => $author,
        'email'           => $senderEmail,
        'userid'          => $senderId,
    ];

    $attempt = 0;
    $last    = null;

    while (true) {
        $attempt++;
        $res = postJson("{$serverUrl}?action=submit", $payload);
        $last = $res;

        if (($res['ok'] ?? false) === true) {
            return $res;
        }

        // Only retry transient failures (5xx or network). Never retry 4xx.
        $http = (int)($res['_http'] ?? 0);
        $retryable = ($http === 0) || ($http >= 500);
        if (!$retryable || $attempt > $retryCount) {
            return $res;
        }

        $wait = $retryDelayMs * $attempt;
        fwrite(STDERR, "  ⚠ attempt {$attempt} failed ({$http}); retrying in {$wait}ms…\n");
        usleep($wait * 1000);
    }
}

// ============================================================
// CSV PARSING
// ============================================================
$fh = fopen($csvPath, 'r');
if (!$fh) {
    fwrite(STDERR, "Cannot open CSV\n");
    exit(1);
}

$header = fgetcsv($fh);
if (!$header) {
    fwrite(STDERR, "Empty CSV\n");
    exit(1);
}

// Normalize header: trim, lowercase, strip UTF-8 BOM on first cell.
$header = array_map(function ($h, $i) {
    $h = strtolower(trim((string)$h));
    if ($i === 0) {
        $h = preg_replace('/^\xEF\xBB\xBF/', '', $h);
    }
    return $h;
}, $header, array_keys($header));

$msgCol = array_search('anonymous_message', $header, true);
$catCol = array_search('category', $header, true);

if ($msgCol === false) {
    fwrite(STDERR, "CSV must include an 'anonymous_message' column.\n");
    fwrite(STDERR, "Found columns: " . implode(', ', $header) . "\n");
    exit(1);
}

// ============================================================
// SEND
// ============================================================
echo "→ Sending to @{$AUTHOR} from @{$SENDER_NAME}…\n";

if ($dryRun) {
    // In dry-run we don't need a real sender id.
    $sender = ['userid' => '(dry-run)'];
} else {
    $sender = resolveSender($SERVER_URL, $SENDER_EMAIL, $SENDER_NAME);
}
$senderId = $sender['userid'];

$total  = 0;
$ok     = 0;
$failed = [];

while (($row = fgetcsv($fh)) !== false) {
    // Skip truly blank lines.
    if ($row === [null] || count($row) === 0) continue;

    $message = trim((string)($row[$msgCol] ?? ''));
    if ($message === '') continue;

    $category = $catCol !== false ? trim((string)($row[$catCol] ?? '')) : '';
    $total++;

    $preview = mb_strimwidth($message, 0, 60, '…');
    $tag     = $category !== '' ? " [{$category}]" : '';

    if ($dryRun) {
        $ok++;
        printf("  · would send #%d%s  %s\n", $total, $tag, $preview);
        continue;
    }

    $res = submitMessage(
        $SERVER_URL,
        $AUTHOR,
        $SENDER_EMAIL,
        $senderId,
        $message,
        $RETRY_COUNT,
        $RETRY_DELAY_MS
    );

    if (($res['ok'] ?? false) === true) {
        $ok++;
        printf("  ✓ #%s%s  %s\n", $res['id'] ?? '?', $tag, $preview);
    } else {
        $err = $res['error'] ?? 'unknown';
        $http = (int)($res['_http'] ?? 0);
        $failed[] = [
            'category' => $category,
            'message'  => $message,
            'error'    => $err,
            'http'     => $http,
        ];
        printf("  ✗%s  %s  (HTTP %d, %s)\n", $tag, $preview, $http, $err);
    }

    if ($DELAY_MS > 0) {
        usleep($DELAY_MS * 1000);
    }
}

fclose($fh);

// ============================================================
// SUMMARY
// ============================================================
echo "\n";
echo "╭─ Summary ─────────────────────────────────────────────\n";
echo "│ Total   : {$total}\n";
echo "│ Sent    : {$ok}\n";
echo "│ Failed  : " . count($failed) . "\n";
echo "╰───────────────────────────────────────────────────────\n";

if ($failed) {
    echo "\n  Failures:\n";
    foreach ($failed as $f) {
        echo "    - [{$f['category']}] HTTP {$f['http']} — {$f['error']}\n";
        echo "      " . mb_strimwidth($f['message'], 0, 90, '…') . "\n";
    }
    exit(2);
}

echo "\nDone.\n";
exit(0);