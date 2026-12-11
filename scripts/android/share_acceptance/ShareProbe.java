package com.trollm.acceptance.share;

import android.app.Activity;
import android.content.ClipData;
import android.content.ContentProvider;
import android.content.ContentValues;
import android.content.Intent;
import android.database.Cursor;
import android.net.Uri;
import android.os.Bundle;
import android.os.ParcelFileDescriptor;
import android.util.Base64;
import android.widget.TextView;
import java.io.File;
import java.io.FileNotFoundException;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.util.ArrayList;
import java.util.Arrays;
import org.json.JSONObject;

/** Test-only sender and recipient. The only inputs it originates are synthetic. */
public final class ShareProbe {
    private static final String AUTHORITY = "com.trollm.acceptance.share.synthetic";
    private static final String PASSAGE = "Synthetic passage for trollm Android share acceptance.";
    private static final String URL = "https://example.invalid/share-fixture";
    private static final String REPORT = "stub model response";
    private static final int FILE_BOUND = 8 * 1024 * 1024;

    private ShareProbe() {}

    public static final class Sender extends Activity {
        @Override public void onCreate(Bundle saved) {
            super.onCreate(saved);
            try {
                Intent request = getIntent();
                Intent share = createShare(request.getStringExtra("fixture"));
                String target = request.getStringExtra("target");
                if (target != null) {
                    if (!target.equals("com.trollm.app") && !target.equals("com.trollm.app.diagnostic.rc")) {
                        throw new IllegalArgumentException("unsupported target");
                    }
                    share.setPackage(target);
                }
                Intent launch = request.getBooleanExtra("direct", false) ? share
                    : Intent.createChooser(share, "Share synthetic fixture");
                startActivity(launch);
                finish();
            } catch (RuntimeException error) {
                show(this, "Could not deliver the synthetic share.");
            }
        }

        private static Intent createShare(String fixture) {
            Intent share = new Intent(Intent.ACTION_SEND);
            if (fixture == null || fixture.equals("text")) {
                share.setType("text/plain").putExtra(Intent.EXTRA_TEXT, PASSAGE);
                return share;
            }
            if (fixture.equals("url") || fixture.equals("url-list")) {
                boolean list = fixture.equals("url-list");
                share.setType(list ? "text/uri-list" : "text/plain")
                    .putExtra(Intent.EXTRA_TEXT, list ? "# Synthetic fixture\r\n" + URL + "\r\n" : URL);
                return share;
            }
            if (fixture.equals("multi")) {
                String[] supported = {"*/*"};
                Uri png = uri("image");
                Uri wave = uri("audio");
                Uri pdf = uri("pdf");
                ArrayList<Uri> streams = new ArrayList<>(Arrays.asList(png, wave));
                ClipData clip = new ClipData("Synthetic files", supported, new ClipData.Item(wave));
                clip.addItem(new ClipData.Item(pdf));
                share.setAction(Intent.ACTION_SEND_MULTIPLE).setType("*/*")
                    .putParcelableArrayListExtra(Intent.EXTRA_STREAM, streams);
                share.setClipData(clip);
                return share.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION);
            }
            String providerType = mime(fixture);
            if (providerType == null) throw new IllegalArgumentException("unknown fixture");
            Uri file = uri(fixture);
            String intentType = fixture.equals("mismatch") ? "image/png" : providerType;
            share.setType(intentType);
            share.setClipData(new ClipData("Synthetic file", new String[] {intentType}, new ClipData.Item(file)));
            if (!fixture.equals("ungranted")) {
                share.putExtra(Intent.EXTRA_STREAM, file);
                share.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION);
            }
            return share;
        }
    }

    public static final class Recipient extends Activity {
        private Uri savedUri;

        @Override public void onCreate(Bundle saved) {
            super.onCreate(saved);
            if (saved != null) savedUri = saved.getParcelable("uri", Uri.class);
            if (savedUri == null) savedUri = getIntent().getParcelableExtra(Intent.EXTRA_STREAM, Uri.class);
            inspect();
        }

        @Override public void onSaveInstanceState(Bundle state) {
            super.onSaveInstanceState(state);
            state.putParcelable("uri", savedUri);
        }

        private void inspect() {
            deleteFile("receipt.json");
            show(this, "Checking synthetic result");
            new Thread(() -> {
                String label = "Synthetic result unavailable";
                try {
                    JSONObject receipt = new JSONObject();
                    if (savedUri != null) {
                        Uri uri = savedUri;
                        String authority = uri.getAuthority();
                        if (!"content".equals(uri.getScheme()) || authority == null ||
                                !authority.matches("com\\.trollm\\.app(?:\\.diagnostic\\.rc)?\\.(?:flow-results|diagnostics)")) {
                            throw new IllegalArgumentException("unexpected share source");
                        }
                        MessageDigest digest = MessageDigest.getInstance("SHA-256");
                        int count = 0;
                        try (InputStream input = getContentResolver().openInputStream(uri)) {
                            if (input == null) throw new IOException("provider unavailable");
                            byte[] chunk = new byte[16384];
                            for (int size; (size = input.read(chunk)) != -1; ) {
                                count += size;
                                if (count > 2 * FILE_BOUND) throw new IOException("share exceeds fixture limit");
                                digest.update(chunk, 0, size);
                            }
                        }
                        receipt.put("sizeBytes", count).put("sha256", hex(digest.digest()))
                            .put("mimeType", getContentResolver().getType(uri));
                        label = "Synthetic file received";
                    } else {
                        CharSequence text = getIntent().getCharSequenceExtra(Intent.EXTRA_TEXT);
                        if (text == null || !REPORT.equals(text.toString())) {
                            throw new IllegalArgumentException("unexpected report");
                        }
                        receipt.put("stubReport", true);
                        label = "Synthetic report received";
                    }
                    try (FileOutputStream out = openFileOutput("receipt.json", MODE_PRIVATE)) {
                        out.write(receipt.toString().getBytes(StandardCharsets.UTF_8));
                    }
                } catch (Exception ignored) {
                    deleteFile("receipt.json");
                    label = "Synthetic result unavailable";
                }
                String result = label;
                runOnUiThread(() -> {
                    show(this, result);
                    if (savedUri != null) ((TextView) findViewById(android.R.id.content)
                        .findViewWithTag("probe-status")).setOnClickListener(view -> inspect());
                });
            }, "share-fixture-recipient").start();
        }
    }

    public static final class Files extends ContentProvider {
        @Override public boolean onCreate() { return true; }
        @Override public String getType(Uri uri) { return mime(name(uri)); }

        @Override public ParcelFileDescriptor openFile(Uri uri, String mode) throws FileNotFoundException {
            String name = name(uri);
            if (!"r".equals(mode) || mime(name) == null) throw new FileNotFoundException();
            try {
                if (name.equals("oversize")) {
                    ParcelFileDescriptor[] pipe = ParcelFileDescriptor.createPipe();
                    new Thread(() -> {
                        try (ParcelFileDescriptor.AutoCloseOutputStream output =
                                new ParcelFileDescriptor.AutoCloseOutputStream(pipe[1])) {
                            byte[] bytes = new byte[16384];
                            for (int remaining = FILE_BOUND + 1; remaining > 0;) {
                                int count = Math.min(remaining, bytes.length);
                                output.write(bytes, 0, count);
                                remaining -= count;
                            }
                        } catch (IOException ignored) { /* receiver can close at its limit */ }
                    }, "share-fixture-oversize").start();
                    return pipe[0];
                }
                File file = new File(getContext().getCacheDir(), name);
                try (FileOutputStream out = new FileOutputStream(file)) {
                    out.write(contents(name));
                }
                return ParcelFileDescriptor.open(file, ParcelFileDescriptor.MODE_READ_ONLY);
            } catch (IOException failure) {
                throw new FileNotFoundException();
            }
        }

        @Override public Cursor query(Uri uri, String[] projection, String selection, String[] args, String sort) {
            return null;
        }
        @Override public Uri insert(Uri uri, ContentValues values) { throw new UnsupportedOperationException(); }
        @Override public int update(Uri uri, ContentValues values, String selection, String[] args) {
            throw new UnsupportedOperationException();
        }
        @Override public int delete(Uri uri, String selection, String[] args) { throw new UnsupportedOperationException(); }
    }

    private static String name(Uri uri) {
        return uri.getPathSegments().size() == 1 ? uri.getLastPathSegment() : "";
    }

    private static Uri uri(String name) {
        return new Uri.Builder().scheme("content").authority(AUTHORITY).appendPath(name).build();
    }

    private static String mime(String name) {
        switch (name) {
            case "image": case "bad-header": return "image/png";
            case "audio": return "audio/wav";
            case "pdf": case "mismatch": case "ungranted": return "application/pdf";
            case "oversize": return "application/octet-stream";
            default: return null;
        }
    }

    private static byte[] contents(String name) {
        switch (name) {
            case "image":
                return Base64.decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+NLn8AAAAASUVORK5CYII=", Base64.DEFAULT);
            case "audio":
                return new byte[] {'R', 'I', 'F', 'F', 36, 0, 0, 0, 'W', 'A', 'V', 'E', 'f', 'm', 't', ' ', 16, 0, 0, 0,
                    1, 0, 1, 0, 64, 31, 0, 0, 64, 31, 0, 0, 1, 0, 8, 0, 'd', 'a', 't', 'a', 0, 0, 0, 0};
            case "bad-header":
                return "Synthetic bytes without a PNG header".getBytes(StandardCharsets.UTF_8);
            default:
                return "%PDF-1.4\n%Synthetic fixture\n%%EOF\n".getBytes(StandardCharsets.UTF_8);
        }
    }

    private static String hex(byte[] bytes) {
        final char[] digits = "0123456789abcdef".toCharArray();
        final char[] output = new char[bytes.length * 2];
        for (int i = 0; i < bytes.length; i++) {
            output[i * 2] = digits[(bytes[i] & 255) >> 4];
            output[i * 2 + 1] = digits[bytes[i] & 15];
        }
        return new String(output);
    }

    private static void show(Activity activity, String message) {
        TextView text = new TextView(activity);
        text.setText(message);
        text.setTextSize(22);
        text.setPadding(24, 56, 24, 24);
        text.setTag("probe-status");
        activity.setContentView(text);
    }
}
