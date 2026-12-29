package de.simpleoffice4me.android;

import android.Manifest;
import android.app.Activity;
import android.app.AlertDialog;
import android.media.projection.MediaProjectionManager;
import android.content.ActivityNotFoundException;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.PackageManager;
import android.content.res.AssetManager;
import android.net.Uri;
import android.nfc.NfcAdapter;
import android.nfc.Tag;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.provider.Settings;
import android.provider.DocumentsContract;
import android.view.Gravity;
import android.view.View;
import android.webkit.CookieManager;
import android.webkit.JavascriptInterface;
import android.webkit.PermissionRequest;
import android.webkit.ValueCallback;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebResourceResponse;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.FrameLayout;
import android.widget.ProgressBar;
import android.widget.TextView;
import android.widget.Toast;

import com.chaquo.python.PyObject;
import com.chaquo.python.Python;
import com.chaquo.python.android.AndroidPlatform;
import com.google.mlkit.vision.codescanner.GmsBarcodeScanner;
import com.google.mlkit.vision.codescanner.GmsBarcodeScanning;

import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.util.ArrayList;
import java.util.HashSet;
import java.util.List;
import java.util.Locale;
import java.util.Set;
import java.util.UUID;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Semaphore;

public class MainActivity extends Activity {
    private static final String LOCAL_URL = "http://127.0.0.1:8765/";
    private static final String RUNTIME_PREFS = "simpleoffice-runtime";
    private static final String RUNTIME_VERSION = "bundle-version";
    private static final int WEB_CAPTURE_PERMISSION_REQUEST = 701;
    private static final int FILE_CHOOSER_REQUEST = 702;
    private static final int AUDIO_PERMISSION_REQUEST = 703;
    private static final int SCREEN_CAPTURE_REQUEST = 704;
    private static final int LOCAL_FOLDER_REQUEST = 705;
    private static final int FOLDER_IMPORT_REQUEST = 706;

    private final ExecutorService executor = Executors.newSingleThreadExecutor();
    private final Semaphore pdfRenderSlots = new Semaphore(2);
    private final Handler mainHandler = new Handler(Looper.getMainLooper());
    private final String nativeBridgeToken = UUID.randomUUID().toString();
    private final Object offlineSpeechOwner = new Object();
    private volatile boolean offlineSpeechResumed;
    private volatile String offlineSpeechSettingsNonce = "";
    private final AndroidAudioStreamer audioStreamer = new AndroidAudioStreamer();
    private volatile long broadcastAudioPageEpoch;
    private volatile boolean replacementRetiring;
    private boolean runtimeStartBlocked;
    private AndroidBroadcastSetup broadcastAudioSetup;
    private final AndroidIntentRouter intentRouter = new AndroidIntentRouter();
    private AlertDialog smsShareDialog;
    private final AndroidSmsImportController smsImport = new AndroidSmsImportController(this, mainHandler);
    private final AndroidIntakeBarcodeBridge intakeBarcode = new AndroidIntakeBarcodeBridge(this, mainHandler);
    private volatile AndroidDownloadHandler downloadHandler;
    private volatile boolean acousticPageReady;
    private AndroidGoogleAuthorization googleAuthorization;
    private AndroidOfflineWorksetStore offlineWorksetStore;
    private AndroidLocalFolderRegistry localFolderRegistry;
    private AndroidPcFolderConsent pcFolderConsent;
    private AndroidLocalFolderNames localFolderNames;
    private volatile String localFolderOwner = "";
    private volatile boolean localFolderPageReady;
    private volatile String pendingLocalFolderOwner = "";
    private WebView webView;
    private ProgressBar progress;
    private TextView status;
    private Bundle pendingWebState;
    private final AndroidWebPermissionFlow<PermissionRequest> webPermissionFlow =
            new AndroidWebPermissionFlow<>(new AndroidWebPermissionFlow.Host<>() {
                @Override
                public boolean canHandle(PermissionRequest request) {
                    return localPageVisible && !mainFrameLoadFailed
                            && isTrustedLocalOrigin(request.getOrigin());
                }

                @Override
                public String permissionFor(String resource) {
                    return webCapturePermission(resource);
                }

                @Override
                public boolean hasPermission(String permission) {
                    return checkSelfPermission(permission) == PackageManager.PERMISSION_GRANTED;
                }

                @Override
                public void requestPermissions(String[] permissions) {
                    MainActivity.this.requestPermissions(permissions, WEB_CAPTURE_PERMISSION_REQUEST);
                }

                @Override
                public void grant(PermissionRequest request, String[] resources) {
                    finishWebPermissionRequest(request, resources);
                }

                @Override
                public void deny(PermissionRequest request) {
                    finishWebPermissionRequest(request, null);
                }
            });
    private ValueCallback<Uri[]> fileChooserCallback;
    private AndroidPhotoCapture photoCapture;
    private volatile String pendingLocalFolderId = "";
    private volatile String pendingLocalFolderResult = "";
    private volatile boolean localFolderSelectionPending;
    private volatile Uri pendingLocalFolderImportUri;
    private volatile boolean folderImportSelectionPending;
    private volatile String pendingFolderImportCsrf = "";
    private volatile String pendingFolderImportOwner = "";
    private volatile long pendingFolderImportEpoch = -1;
    private volatile String queuedFolderImportCsrf = "";
    private volatile String queuedFolderImportOwner = "";
    private volatile long folderImportVerifiedEpoch = -1;
    private volatile String queuedFolderImportId = "";
    private volatile boolean queuedFolderImportResumePending;
    private volatile AndroidFolderImportTask folderImportTask;
    private static final AndroidFolderImportRetirements retiredFolderImports = new AndroidFolderImportRetirements();
    private final AndroidFolderImportRetirements.Tracker folderImportRetirement =
            new AndroidFolderImportRetirements.Tracker();
    private volatile boolean folderImportEnglish;
    private final List<Uri> queuedFolderImportUris = new ArrayList<>();
    private final List<Uri> queuedFolderImportOwnedGrants = new ArrayList<>();
    private NfcAdapter nfcAdapter;
    private String nfcRequestId = "";
    private Runnable nfcTimeout;
    private volatile long nfcPageEpoch;
    private boolean nfcResumed;
    private volatile boolean localPageVisible;
    // Written on the WebView UI thread, read by @JavascriptInterface worker threads.
    private volatile String currentWebViewUrl = "";
    private volatile boolean deviceSourcePageReady;
    private AndroidDeviceSourcePreview deviceSourcePreview;
    private AndroidManagedSync managedSync;
    private boolean mainFrameLoadFailed;
    private boolean bundledBackendReady;
    private boolean motionResumed;
    private AndroidMotionPage motionPage;
    private String pendingBarcodeResult;
    private String pendingBarcodeStatus;
    private record PendingAudio(String targets, int bitrate) {}
    private volatile PendingAudio pendingAudio;
    private android.media.ToneGenerator audioTestTone;
    private static final String AUDIO_STREAM_PAGE = LOCAL_URL + "admin/mini-services/audio/streamer";
    private volatile boolean screenCapturePermissionPending;
    private volatile String screenCapturePermissionGeneration = "";
    private volatile String screenCaptureGeneration = "";
    private final Object screenCaptureAttachment = new Object();

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        if (runtimeStartBlocked) {
            status = new TextView(this);
            status.setPadding(32, 32, 32, 32);
            status.setText(R.string.startup_replacement_view_blocked);
            setContentView(status);
            AndroidContentInsets.apply(status);
            return;
        }
        pendingWebState = savedInstanceState;
        nfcAdapter = NfcAdapter.getDefaultAdapter(this);
        intentRouter.accept(getIntent());
        downloadHandler = new AndroidDownloadHandler(this);
        googleAuthorization = new AndroidGoogleAuthorization(this, this::handleGoogleAuthorizationResult);
        offlineWorksetStore = new AndroidOfflineWorksetStore(this);
        localFolderRegistry = new AndroidLocalFolderRegistry(this);
        pcFolderConsent = new AndroidPcFolderConsent(this, localFolderRegistry);
        localFolderNames = new AndroidLocalFolderNames(this, localFolderRegistry, new AndroidLocalFolderNames.Listener() {
            @Override public void scanned(String id, String owner, String state, JSONArray files, boolean limited) {
                publishLocalFolderNames(id, owner, state, files, limited);
            }

            @Override public void open(String id, String owner, String state, Uri uri, String mime) {
                openLocalFolderDocument(id, owner, state, uri, mime);
            }
        });
        AndroidFolderImportGrantStore.ResumeState resume =
                AndroidFolderImportGrantStore.restoreResume(this);
        Set<Uri> retainedGrants = new HashSet<>();
        if (resume != null) {
            synchronized (queuedFolderImportUris) {
                queuedFolderImportUris.addAll(resume.trees);
                queuedFolderImportOwnedGrants.addAll(resume.owned);
                queuedFolderImportId = resume.importId;
                queuedFolderImportOwner = resume.ownerId;
                queuedFolderImportResumePending = true;
            }
            retainedGrants.addAll(resume.owned);
        }
        AndroidFolderImportGrantStore.cleanupAbandoned(this, retainedGrants);
        screenCaptureGeneration = AndroidBroadcastOwnerGate.PROCESS.screenGeneration();
        ScreenCaptureService.attachListener(screenCaptureGeneration, screenCaptureAttachment,
                this::dispatchNativeScreenEvent);
        buildUi();
        executor.execute(this::prepareAndStartBackend);
    }

    @Override
    protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        if (runtimeStartBlocked || replacementRetiring) return;
        setIntent(intent);
        intentRouter.accept(intent);
        if (webView != null && isLocalUrl(webView.getUrl())) {
            if (!navigateToPendingIntent(webView, webView.getUrl())) {
                injectPendingShareUi(webView, webView.getUrl());
                offerSharedSms(webView, webView.getUrl());
            }
        }
    }

    private void buildUi() {
        FrameLayout root = new FrameLayout(this);
        webView = new WebView(this);
        progress = new ProgressBar(this);
        status = new TextView(this);
        status.setText("SimpleOffice4Me wird gestartet …");
        status.setTextSize(18f);
        status.setPadding(32, 32, 32, 32);
        status.setGravity(Gravity.CENTER_HORIZONTAL);
        status.setTextIsSelectable(true);
        progress.setContentDescription("SimpleOffice4Me wird gestartet");

        root.addView(webView, new FrameLayout.LayoutParams(
                FrameLayout.LayoutParams.MATCH_PARENT,
                FrameLayout.LayoutParams.MATCH_PARENT));
        root.addView(status, new FrameLayout.LayoutParams(
                FrameLayout.LayoutParams.MATCH_PARENT,
                FrameLayout.LayoutParams.WRAP_CONTENT));
        FrameLayout.LayoutParams progressParams = new FrameLayout.LayoutParams(96, 96);
        progressParams.gravity = Gravity.CENTER;
        root.addView(progress, progressParams);
        setContentView(root);
        AndroidContentInsets.apply(root);

        WebView.setWebContentsDebuggingEnabled(BuildConfig.DEBUG);
        WebSettings settings = webView.getSettings();
        settings.setJavaScriptEnabled(true);
        settings.setDomStorageEnabled(true);
        settings.setAllowFileAccess(false);
        settings.setAllowContentAccess(false);
        settings.setAllowFileAccessFromFileURLs(false);
        settings.setAllowUniversalAccessFromFileURLs(false);
        settings.setMixedContentMode(WebSettings.MIXED_CONTENT_NEVER_ALLOW);
        settings.setMediaPlaybackRequiresUserGesture(true);
        settings.setCacheMode(WebSettings.LOAD_DEFAULT);
        settings.setUserAgentString(settings.getUserAgentString()
                + " SimpleOffice4Me-Android/" + BuildConfig.VERSION_NAME);
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) settings.setSafeBrowsingEnabled(true);

        deviceSourcePreview = new AndroidDeviceSourcePreview(this, this::isDeviceSourcePage);
        managedSync = new AndroidManagedSync(this, this::isDeviceSourcePage, this::showManagedSyncStatus);
        motionPage = new AndroidMotionPage(this, () -> motionResumed && bundledBackendReady
                && !mainFrameLoadFailed && localPageVisible);
        webView.addJavascriptInterface(new NativeBridge(), "SimpleOfficeAndroid");
        photoCapture = new AndroidPhotoCapture(this, message -> mainHandler.post(() ->
                Toast.makeText(MainActivity.this, message, Toast.LENGTH_LONG).show()));
        webView.setWebChromeClient(new WebChromeClient() {
            @Override
            public void onPermissionRequest(PermissionRequest request) {
                mainHandler.post(() -> webPermissionFlow.request(request, request.getResources()));
            }

            @Override
            public void onPermissionRequestCanceled(PermissionRequest request) {
                mainHandler.post(() -> webPermissionFlow.cancel(request));
            }

            @Override
            public boolean onShowFileChooser(
                    WebView view,
                    ValueCallback<Uri[]> callback,
                    FileChooserParams params) {
                if (!localPageVisible || !isLocalUrl(view.getUrl())) {
                    callback.onReceiveValue(null);
                    return true;
                }
                if (fileChooserCallback != null) {
                    fileChooserCallback.onReceiveValue(null);
                    fileChooserCallback = null;
                }
                if (AndroidPhotoCapture.requestedForCapturePage(view.getUrl(), params.isCaptureEnabled(),
                        params.getMode() == FileChooserParams.MODE_OPEN, params.getAcceptTypes())) {
                    photoCapture.open(callback);
                    return true;
                }
                if (params.getMode() == FileChooserParams.MODE_OPEN_MULTIPLE
                        && intentRouter.hasPendingSharedFiles() && isDocumentsIndexUrl(view.getUrl())) {
                    Uri[] shared = intentRouter.consumeSharedFiles();
                    callback.onReceiveValue(shared);
                    showSharedFilesSelected(shared.length);
                    return true;
                }
                fileChooserCallback = callback;
                try {
                    Uri initialFolder = pendingLocalFolderImportUri;
                    pendingLocalFolderImportUri = null;
                    Intent chooser = params.createIntent();
                    if (initialFolder != null && Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                        chooser = new Intent(Intent.ACTION_OPEN_DOCUMENT)
                                .addCategory(Intent.CATEGORY_OPENABLE)
                                .setType("*/*")
                                .addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
                                .putExtra(Intent.EXTRA_ALLOW_MULTIPLE,
                                        params.getMode() == WebChromeClient.FileChooserParams.MODE_OPEN_MULTIPLE);
                        chooser.putExtra(DocumentsContract.EXTRA_INITIAL_URI, initialFolder);
                    }
                    startActivityForResult(chooser, FILE_CHOOSER_REQUEST);
                    return true;
                } catch (ActivityNotFoundException | SecurityException error) {
                    fileChooserCallback = null;
                    callback.onReceiveValue(null);
                    showStatus("Android-Dateiauswahl ist nicht verfügbar.", false);
                    return true;
                }
            }
        });

        webView.setWebViewClient(new WebViewClient() {
            @Override
            public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
                Uri uri = request.getUrl();
                String host = uri.getHost();
                if ("http".equalsIgnoreCase(uri.getScheme())
                        && ("127.0.0.1".equals(host) || "localhost".equals(host))
                        && uri.getPort() == 8765) return false;
                String scheme = uri.getScheme() == null ? "" : uri.getScheme().toLowerCase(Locale.ROOT);
                if ("http".equals(scheme) || "https".equals(scheme)
                        || "mailto".equals(scheme) || "tel".equals(scheme)) {
                    openExternalUri(uri);
                } else {
                    showStatus("Externer Link mit nicht unterstütztem Schema blockiert: " + scheme, false);
                }
                return true;
            }

            @Override
            public void onPageStarted(WebView view, String url, android.graphics.Bitmap favicon) {
                super.onPageStarted(view, url, favicon);
                retireAcousticPage();
                pendingAudio = null;
                broadcastAudioPageEpoch++;
                if (broadcastAudioSetup != null) broadcastAudioSetup.cancel();
                broadcastAudioSetup = null;
                if (isLocalUrl(url) && "/auth/logout".equals(Uri.parse(url).getPath())) {
                    AndroidBroadcastOwnerGate.PROCESS.clear();
                    AndroidBroadcastReceiveService.stopLocally(MainActivity.this);
                }
                photoCapture.cancel();
                motionPage.clear();
                if (smsShareDialog != null) smsShareDialog.dismiss();
                intakeBarcode.onLoadStarted();
                smsImport.onLoadStarted();
                // Default-deny every navigation until a locally served speech page loads.
                view.getSettings().setMediaPlaybackRequiresUserGesture(true);
                offlineSpeechSettingsNonce = "";
                deviceSourcePageReady = false;
                if (deviceSourcePreview != null) deviceSourcePreview.onPageChanged();
                if (managedSync != null) managedSync.onPageChanged();
                webPermissionFlow.denyPending();
                currentWebViewUrl = url == null ? "" : url;
                localFolderOwner = "";
                localFolderPageReady = false;
                pcFolderConsent.stop();
                pendingLocalFolderResult = "";
                if (localFolderNames != null) localFolderNames.clear();
                localPageVisible = isLocalUrl(url);
                nfcPageEpoch++;
                stopNfcReader();
                if (offlineWorksetStore != null) offlineWorksetStore.unbindOwner();
                if (!localPageVisible) return;
                mainFrameLoadFailed = false;
                showStatus(getString(R.string.webview_loading), true);
            }

            @Override
            public void onPageFinished(WebView view, String url) {
                super.onPageFinished(view, url);
                if (replacementRetiring) return;
                acousticPageReady = !mainFrameLoadFailed && isAcousticMediaUrl(url) && url.equals(view.getUrl());
                deviceSourcePageReady = !mainFrameLoadFailed && AndroidDeviceSourcePreview.isPage(url);
                currentWebViewUrl = url == null ? "" : url;
                localPageVisible = isLocalUrl(url);
                if (localPageVisible) {
                    localFolderPageReady = !mainFrameLoadFailed && isLocalFolderSourcePage(url);
                    view.evaluateJavascript(nativeShim(nativeBridgeToken), null);
                    flushPendingLocalFolderResult();
                    flushPendingBarcodeResult();
                    if (navigateToPendingIntent(view, url)) return;
                    if (bundledBackendReady && !mainFrameLoadFailed) {
                        view.getSettings().setMediaPlaybackRequiresUserGesture(!isLocalSpeechPage(url));
                        intakeBarcode.onLoadFinished(view, url);
                        smsImport.onLoadFinished(view, url);
                        bindOfflineSpeechSettings(view, url);
                        motionPage.bind(view, url, nativeBridgeToken);
                    }
                    injectPendingShareUi(view, url);
                    offerSharedSms(view, url);
                    if (!mainFrameLoadFailed) {
                        progress.setVisibility(View.GONE);
                        status.setVisibility(View.GONE);
                    }
                }
            }

            @Override
            public void doUpdateVisitedHistory(WebView view, String url, boolean isReload) {
                super.doUpdateVisitedHistory(view, url, isReload);
                if (isReload || !isAcousticMediaUrl(url)) retireAcousticPage();
                intakeBarcode.onHistory(url, isReload);
                if (isReload || !AndroidMotionPage.URL.equals(url)) motionPage.clear();
                smsImport.onHistory(url);
                if (isReload || !isNfcInventoryPage(url)) {
                    nfcPageEpoch++;
                    stopNfcReader();
                }
                if (isReload || !isOfflineSpeechSettingsPage(url)) offlineSpeechSettingsNonce = "";
            }

            @Override
            public void onReceivedError(WebView view, WebResourceRequest request, WebResourceError error) {
                super.onReceivedError(view, request, error);
                if (request.isForMainFrame()) {
                    motionPage.clear();
                    nfcPageEpoch++;
                    intakeBarcode.onLoadFailed();
                    smsImport.onLoadFailed();
                    offlineSpeechSettingsNonce = "";
                    deviceSourcePageReady = false;
                    if (deviceSourcePreview != null) deviceSourcePreview.onPageChanged();
                    if (managedSync != null) managedSync.onPageChanged();
                    mainFrameLoadFailed = true;
                    retireAcousticPage();
                    localPageVisible = false;
                    stopNfcReader();
                    webPermissionFlow.denyPending();
                    showStatus(getString(R.string.webview_load_failed, error.getErrorCode()), false);
                }
            }

            @Override
            public void onReceivedHttpError(
                    WebView view,
                    WebResourceRequest request,
                    WebResourceResponse errorResponse) {
                super.onReceivedHttpError(view, request, errorResponse);
                if (request.isForMainFrame()) {
                    motionPage.clear();
                    intakeBarcode.onLoadFailed();
                    smsImport.onLoadFailed();
                    offlineSpeechSettingsNonce = "";
                }
                if (request.isForMainFrame() && errorResponse.getStatusCode() >= 500) {
                    retireAcousticPage();
                    mainFrameLoadFailed = true;
                    webPermissionFlow.denyPending();
                    showStatus(getString(R.string.webview_http_server_error, errorResponse.getStatusCode()), false);
                }
            }
        });

        webView.setDownloadListener((url, userAgent, contentDisposition, mimeType, contentLength) -> {
            if (downloadHandler != null && downloadHandler.begin(url, userAgent, contentDisposition, mimeType)) return;
            try {
                openExternalUri(Uri.parse(url));
            } catch (Exception error) {
                showStatus("Download-Link konnte nicht geöffnet werden.", false);
            }
        });
    }

    private void openExternalUri(Uri uri) {
        try {
            startActivity(new Intent(Intent.ACTION_VIEW, uri));
        } catch (ActivityNotFoundException error) {
            showStatus("Keine passende App für diesen Link gefunden.", false);
        }
    }

    private boolean navigateToPendingIntent(WebView view, String currentUrl) {
        if (!intentRouter.hasPendingNavigation() || !isLocalUrl(currentUrl)) return false;
        String currentPath = Uri.parse(currentUrl).getPath();
        if (currentPath != null && currentPath.startsWith("/auth/")) return false;
        String target = intentRouter.pendingNavigationPath();
        if (samePath(currentPath, target)) {
            if (SmsShareText.PATH.equals(target)) intentRouter.navigationTargetReached();
            else intentRouter.clearPendingNavigation();
            return false;
        }
        intentRouter.clearPendingNavigation();
        view.loadUrl(localUrl(target));
        return true;
    }

    private static boolean samePath(String first, String second) {
        if (first == null || second == null) return false;
        return trimTrailingSlash(first).equals(trimTrailingSlash(second));
    }

    private static String trimTrailingSlash(String value) {
        return value.length() > 1 && value.endsWith("/")
                ? value.substring(0, value.length() - 1) : value;
    }

    private static String localUrl(String path) {
        if (path == null || path.isEmpty() || "/".equals(path)) return LOCAL_URL;
        return LOCAL_URL + (path.startsWith("/") ? path.substring(1) : path);
    }

    private static boolean isLocalSpeechPage(String value) {
        if (!isLocalUrl(value)) return false;
        Uri url = Uri.parse(value);
        if (url.getUserInfo() != null) return false;
        String path = url.getPath();
        if (path == null) return false;
        // A deliberate lesson/replay click renders a WAV asynchronously. Keep
        // the default media gesture gate on every other WebView page.
        return switch (trimTrailingSlash(path)) {
            case "/kids/lernen", "/kids/lernen/spielpause", "/kids/lernen/silben",
                    "/kids/zuordnen", "/kids/numbers", "/documents/mail/reader", "/setup/optional" -> true;
            default -> path.matches("^/documents/reader/[A-Za-z0-9._-]{1,200}(/text)?$")
                    || path.matches("^/documents/[A-Za-z0-9._-]{1,200}/eml-preview$");
        };
    }

    private static boolean isOfflineSpeechSettingsPage(String url) {
        if (url == null) return false;
        int anchor = url.indexOf('#');
        return localUrl("/setup/optional").equals(anchor < 0 ? url : url.substring(0, anchor));
    }

    private void bindOfflineSpeechSettings(WebView view, String url) {
        if (!isOfflineSpeechSettingsPage(url) || !url.equals(view.getUrl())) return;
        String nonce = UUID.randomUUID().toString();
        offlineSpeechSettingsNonce = nonce;
        view.evaluateJavascript("(function(token,nonce){"
                + "const button=document.querySelector('[data-android-offline-speech-settings]');"
                + "const note=document.querySelector('[data-android-offline-speech-settings-status]');"
                + "if(!button||!note)return;button.hidden=false;button.disabled=false;"
                + "button.onclick=event=>{if(!event.isTrusted)return;"
                + "const en=document.documentElement.lang==='en';"
                + "const state=window.SimpleOfficeAndroid.openOfflineSpeechSettings(token,nonce);"
                + "button.disabled=state==='pending';"
                + "note.textContent=state==='pending'?(en?'Opening Android settings …':'Android-Einstellungen werden geöffnet …')"
                + ":(en?'Open Text-to-speech in Android settings.':'Öffne die Text-in-Sprache-Ausgabe in den Android-Einstellungen.');};"
                + "})(" + JSONObject.quote(nativeBridgeToken) + "," + JSONObject.quote(nonce) + ");", null);
    }

    private boolean offlineSpeechSettingsAllowed(String token, String nonce) {
        return bridgeAllowed(token) && offlineSpeechResumed && nonce != null && !nonce.isEmpty()
                && nonce.equals(offlineSpeechSettingsNonce) && isOfflineSpeechSettingsPage(currentWebViewUrl);
    }

    private void openOfflineSpeechSettingsUi(String token, String nonce) {
        if (!offlineSpeechSettingsAllowed(token, nonce) || webView == null
                || !isOfflineSpeechSettingsPage(webView.getUrl())) return;
        boolean opened = false;
        try {
            startActivity(new Intent("com.android.settings.TTS_SETTINGS").setPackage("com.android.settings"));
            opened = true;
        } catch (ActivityNotFoundException | SecurityException ignored) {
            // Not all Android vendors expose the dedicated settings activity.
        }
        webView.evaluateJavascript("(function(opened){"
                + "const note=document.querySelector('[data-android-offline-speech-settings-status]');if(!note)return;"
                + "const button=document.querySelector('[data-android-offline-speech-settings]');"
                + "if(button&&!opened)button.disabled=false;"
                + "const en=document.documentElement.lang==='en';note.textContent=opened"
                + "?(en?'Return here and reload the voice list.':'Kehre hierher zurück und lade die Stimmliste neu.')"
                + ":(en?'Open Text-to-speech in Android settings.':'Öffne die Text-in-Sprache-Ausgabe in den Android-Einstellungen.');"
                + "})(" + opened + ");", null);
    }

    private static boolean isDocumentsIndexUrl(String value) {
        if (!isLocalUrl(value)) return false;
        String path = Uri.parse(value).getPath();
        return "/documents".equals(trimTrailingSlash(path == null ? "" : path));
    }

    private static boolean isDocumentsUploadPage(String value) {
        if (!isLocalUrl(value)) return false;
        String path = Uri.parse(value).getPath();
        String normalized = trimTrailingSlash(path == null ? "" : path);
        return "/documents".equals(normalized) || "/documents/inbox".equals(normalized);
    }

    private void injectPendingShareUi(WebView view, String url) {
        if (!intentRouter.hasPendingSharedFiles() || !isLocalUrl(url)) return;
        String path = Uri.parse(url).getPath();
        if (path != null && path.startsWith("/auth/")) return;
        int count = intentRouter.pendingSharedFileCount();
        String script = "(function(count){"
                + "let box=document.getElementById('android-share-import');if(box)box.remove();"
                + "const root=document.getElementById('main-content')||document.querySelector('main')||document.body;if(!root)return;"
                + "box=document.createElement('div');box.id='android-share-import';box.className='alert alert-primary d-flex flex-wrap align-items-center justify-content-between gap-2';"
                + "const text=document.createElement('span');text.textContent='Android hat '+count+' Datei(en) an SimpleOffice geteilt.';"
                + "const button=document.createElement('button');button.type='button';button.className='btn btn-sm btn-primary';"
                + "const input=document.querySelector('input[type=file][name=files]');"
                + "if(input){button.textContent='Dateien übernehmen';button.addEventListener('click',()=>input.click());}"
                + "else{button.textContent='Zu Dokumenten';button.addEventListener('click',()=>{window.location.href='/documents';});}"
                + "box.append(text,button);root.insertBefore(box,root.firstChild);"
                + "})(" + count + ");";
        view.evaluateJavascript(script, null);
    }

    private void offerSharedSms(WebView view, String url) {
        if (!bundledBackendReady || mainFrameLoadFailed || !SmsShareText.URL.equals(url)
                || !url.equals(view.getUrl()) || isFinishing() || isDestroyed()) return;
        String text = intentRouter.takePendingSmsText();
        if (text.isEmpty()) return;
        if (smsShareDialog != null) smsShareDialog.dismiss();
        smsShareDialog = new AlertDialog.Builder(this)
                .setTitle(R.string.sms_share_title)
                .setMessage(R.string.sms_share_review)
                .setNegativeButton(android.R.string.cancel, null)
                .setPositiveButton(R.string.sms_share_use, (dialog, which) -> {
                    if (!bundledBackendReady || mainFrameLoadFailed || !SmsShareText.URL.equals(view.getUrl())) return;
                    view.evaluateJavascript(SmsShareText.fillScript(text), filled -> {
                        if (!isFinishing() && !isDestroyed() && !"true".equals(filled)) {
                            android.widget.Toast.makeText(this, R.string.sms_share_not_copied,
                                    android.widget.Toast.LENGTH_LONG).show();
                        }
                    });
                }).create();
        smsShareDialog.setOnDismissListener(dialog -> {
            if (smsShareDialog == dialog) smsShareDialog = null;
        });
        smsShareDialog.show();
    }

    private void showSharedFilesSelected(int count) {
        if (webView == null || !isLocalUrl(webView.getUrl())) return;
        String script = "(function(count){const box=document.getElementById('android-share-import');if(!box)return;"
                + "box.className='alert alert-success';box.textContent=count+' Android-Datei(en) sind ausgewählt. Mit Vollständig importieren bestätigen.';"
                + "})(" + count + ");";
        webView.evaluateJavascript(script, null);
    }

    private static String nativeShim(String token) {
        String quotedToken = JSONObject.quote(token);
        return "(function(){"
                + "if(!window.SimpleOfficeAndroid)return;"
                + "const bridgeToken=" + quotedToken + ";"
                + "window.SimpleOfficeAcousticMedia={save:(mime,b64)=>window.SimpleOfficeAndroid.saveAcousticMedia(bridgeToken,String(mime),String(b64)),"
                + "beginStream:(mime,size,hash)=>String(window.SimpleOfficeAndroid.beginAcousticStream(bridgeToken,String(mime),Number(size),String(hash))),"
                + "appendStream:(id,offset,b64)=>window.SimpleOfficeAndroid.appendAcousticStream(bridgeToken,String(id),Number(offset),String(b64)),"
                + "finishStream:id=>window.SimpleOfficeAndroid.finishAcousticStream(bridgeToken,String(id)),"
                + "cancelStream:id=>window.SimpleOfficeAndroid.cancelAcousticStream(bridgeToken,String(id))};"
                 + "window.SimpleOfficeFolderImport={"
                  + "add:csrf=>String(window.SimpleOfficeAndroid.addFolderToImportQueue(bridgeToken,String(csrf||''))),"
                  + "count:()=>Number(window.SimpleOfficeAndroid.queuedFolderImportCount(bridgeToken)),"
                  + "queueMessage:()=>String(window.SimpleOfficeAndroid.folderImportQueueMessage(bridgeToken)),"
                  + "prepared:()=>Boolean(window.SimpleOfficeAndroid.folderImportPrepared(bridgeToken)),"
                  + "retryPending:()=>Boolean(window.SimpleOfficeAndroid.folderImportRetryPending(bridgeToken)),"
                  + "running:()=>Boolean(window.SimpleOfficeAndroid.folderImportRunning(bridgeToken)),"
                  + "preview:()=>String(window.SimpleOfficeAndroid.folderImportPreview(bridgeToken)),"
                  + "start:(csrf,maxBytes)=>{const f=document.getElementById('document-upload-form');"
                  + "const stage=f?.dataset.folderStageUrl==='/documents/upload/folder-staging'?f.dataset.folderStageTotalLimit:'-1';"
                  + "return String(window.SimpleOfficeAndroid.startFolderImport(bridgeToken,String(csrf||''),String(maxBytes||''),String(stage??'-1'),document.documentElement.lang==='en'));},"
                 + "cancel:()=>String(window.SimpleOfficeAndroid.cancelFolderImport(bridgeToken))};"
                + "window.SimpleOfficeAndroid.checkFolderImportPageOwner(bridgeToken,"
                + "String(document.querySelector('meta[name=csrf-token]')?.content||''),document.documentElement.lang==='en');"
                + "window.dispatchEvent(new Event('simpleoffice:native-ready'));"
                + "const offlineOwner=String(document.documentElement.dataset.v3AndroidOfflineOwner||'').trim();"
                + "const offlineEnabled=document.documentElement.dataset.v3AndroidOffline==='1'&&offlineOwner!=='';"
                + "const offlineBound=offlineEnabled&&String(window.SimpleOfficeAndroid.bindOfflineOwner(bridgeToken,offlineOwner))==='ok';"
                + "if(offlineBound){window.SimpleOfficeOffline={"
                + "status:()=>JSON.parse(String(window.SimpleOfficeAndroid.offlineStatus(bridgeToken))),"
                + "items:()=>JSON.parse(String(window.SimpleOfficeAndroid.offlineItems(bridgeToken))),"
                + "cache:(id,kind,version,payload,retention,workset)=>String(window.SimpleOfficeAndroid.cacheOfflineItem(bridgeToken,String(id||''),String(kind||''),String(version||''),String(payload==null?'':payload),Number(retention||86400),String(workset||'default'))),"
                + "read:(id,kind)=>JSON.parse(String(window.SimpleOfficeAndroid.readOfflineItem(bridgeToken,String(id||''),String(kind||'')))),"
                + "remove:(id,kind)=>String(window.SimpleOfficeAndroid.removeOfflineItem(bridgeToken,String(id||''),String(kind||''))),"
                + "enqueue:(type,id,baseVersion,payload)=>String(window.SimpleOfficeAndroid.enqueueOfflineMutation(bridgeToken,String(type||''),String(id||''),String(baseVersion||''),String(payload==null?'':payload))),"
                + "outbox:()=>JSON.parse(String(window.SimpleOfficeAndroid.offlineOutbox(bridgeToken))),"
                + "ack:(operationId,status)=>String(window.SimpleOfficeAndroid.acknowledgeOfflineMutation(bridgeToken,String(operationId||''),String(status||''))),"
                + "clear:()=>String(window.SimpleOfficeAndroid.clearOfflineData(bridgeToken)),"
                + "switchAccount:()=>String(window.SimpleOfficeAndroid.switchOfflineAccount(bridgeToken))};}"
                + "else{window.SimpleOfficeAndroid.unbindOfflineOwner(bridgeToken);delete window.SimpleOfficeOffline;}"
                + "const localFolderPage=document.querySelector('[data-local-folder-page]');"
                + "if(localFolderPage&&window.SimpleOfficeAndroid.bindLocalFolderSource(bridgeToken,String(localFolderPage.dataset.androidFolderOwner||''))){"
                + "window.SimpleOfficeLocalFolders={"
                + "list:()=>JSON.parse(String(window.SimpleOfficeAndroid.localFolders(bridgeToken))),"
                + "choose:(id)=>String(window.SimpleOfficeAndroid.chooseLocalFolder(bridgeToken,String(id||''))),"
                + "rename:(id,name,description)=>JSON.parse(String(window.SimpleOfficeAndroid.renameLocalFolder(bridgeToken,String(id||''),String(name||''),String(description||'')))),"
                + "remove:(id)=>String(window.SimpleOfficeAndroid.removeLocalFolder(bridgeToken,String(id||''))),"
                 + "check:(id)=>JSON.parse(String(window.SimpleOfficeAndroid.checkLocalFolder(bridgeToken,String(id||'')))),"
                + "prepareImport:(id)=>String(window.SimpleOfficeAndroid.prepareLocalFolderImport(bridgeToken,String(id||''))),"
                + "scan:(id,requestId)=>String(window.SimpleOfficeAndroid.scanLocalFolderNames(bridgeToken,String(id||''),String(requestId||''))),"
                + "open:(id,requestId)=>String(window.SimpleOfficeAndroid.openLocalFolderName(bridgeToken,String(id||''),String(requestId||''))),"
                + "managePc:(id)=>window.SimpleOfficeAndroid.managePcFolder(bridgeToken,String(id||'')),"
                + "clear:()=>window.SimpleOfficeAndroid.clearLocalFolderNames(bridgeToken)};}"
                  + "window.SimpleOfficePdf=(function(){const pending=new Map();"
                + "window.addEventListener('simpleoffice:pdf-render',event=>{const detail=event.detail||{};const item=pending.get(String(detail.requestId||''));if(!item)return;pending.delete(String(detail.requestId||''));if(detail.ok)item.resolve(detail.result||{});else item.reject(new Error(detail.error||'PDF konnte nicht gerendert werden.'));});"
                + "return {render:(url,page,width)=>new Promise((resolve,reject)=>{const id=(globalThis.crypto&&crypto.randomUUID)?crypto.randomUUID():('pdf-'+Date.now()+'-'+Math.random().toString(16).slice(2));pending.set(id,{resolve,reject});const state=String(window.SimpleOfficeAndroid.requestPdfRender(bridgeToken,id,String(url||''),Number(page||0),Number(width||1024)));if(state!=='ok'){pending.delete(id);reject(new Error(state));}})};})();"
                + "window.dispatchEvent(new Event('simpleoffice:native-ready'));"
                + "window.SimpleOfficeNativeAudio={"
                + "status:()=>JSON.parse(String(window.SimpleOfficeAndroid.audioStatus(bridgeToken))),"
                + "startSender:(targets,bitrate)=>String(window.SimpleOfficeAndroid.startAudioSender(bridgeToken,JSON.stringify(targets||[]),Number(bitrate||64))),"
                + "stopSender:()=>String(window.SimpleOfficeAndroid.stopAudioSender(bridgeToken)),"
                + "startReceiver:(port)=>String(window.SimpleOfficeAndroid.startAudioReceiver(bridgeToken,Number(port||5004))),"
                + "stopReceiver:()=>String(window.SimpleOfficeAndroid.stopAudioReceiver(bridgeToken)),"
                + "protectedSupported:()=>Boolean(window.SimpleOfficeAndroid.protectedAudioReceiverAvailable(bridgeToken)),"
                + "protectedReceiver:csrf=>String(window.SimpleOfficeAndroid.openProtectedAudioReceiver(bridgeToken,String(csrf||''))),"
                + "testTone:()=>String(window.SimpleOfficeAndroid.playLocalAudioTest(bridgeToken))};"
                + "window.SimpleOfficeNativeScreen=(function(){let pending=null,canvas=null,context=null,track=null;"
                + "const ensureCanvas=(width,height)=>{if(!canvas){canvas=document.createElement('canvas');context=canvas.getContext('2d',{alpha:false});}canvas.width=width;canvas.height=height;return canvas;};"
                + "window.addEventListener('simpleoffice:native-screen',event=>{const detail=event.detail||{};"
                + "if(detail.state==='active'&&pending){const target=ensureCanvas(Number(detail.width||1280),Number(detail.height||720));track=target.captureStream(12).getVideoTracks()[0];pending.resolve(new MediaStream([track]));pending=null;}"
                + "else if(detail.state==='frame'&&detail.data&&context){const image=new Image();image.onload=()=>context.drawImage(image,0,0,canvas.width,canvas.height);image.src='data:image/jpeg;base64,'+detail.data;}"
                + "else if((detail.state==='cancelled'||detail.state==='error')&&pending){pending.reject(new Error(detail.message||'Android-Bildschirmfreigabe abgebrochen.'));pending=null;}"
                + "else if(detail.state==='stopped'&&track){track.stop();track=null;}});"
                + "return {openCast:()=>String(window.SimpleOfficeAndroid.openCastSettings(bridgeToken)),"
                + "startShare:()=>new Promise((resolve,reject)=>{if(pending)return reject(new Error('Bildschirmauswahl läuft bereits.'));pending={resolve,reject};const state=String(window.SimpleOfficeAndroid.startScreenCapture(bridgeToken));if(state!=='permission'){pending=null;reject(new Error(state==='busy'?'Bildschirmauswahl läuft bereits.':'MediaProjection ist nicht verfügbar.'));}}),"
                + "stopShare:()=>{if(track){track.stop();track=null;}return String(window.SimpleOfficeAndroid.stopScreenCapture(bridgeToken));}};})();"
                + audioUiShim()
                + googleDriveUiShim()
                + deviceSourcesUiShim()
                + "window.dispatchEvent(new Event('simpleoffice:native-audio-ready'));"
                + "window.SimpleOfficeNativeNfc={"
                + "start:(id)=>String(window.SimpleOfficeAndroid.startNfcScan(bridgeToken,id)),"
                + "stop:(id)=>window.SimpleOfficeAndroid.stopNfcScan(bridgeToken,id)};"
                + "document.addEventListener('click',function(event){"
                + "const trigger=event.target&&event.target.closest?event.target.closest('#start-barcode,#shopping-barcode-scan'):null;"
                + "if(!trigger)return;"
                + "const shopping=trigger.id==='shopping-barcode-scan';"
                + "if(!shopping&&('BarcodeDetector' in window))return;"
                + "event.preventDefault();event.stopImmediatePropagation();"
                + "const state=String(window.SimpleOfficeAndroid.startBarcodeScan(bridgeToken));"
                + "const status=document.getElementById(shopping?'shopping-scan-status':'scan-status');"
                + "if(status){status.className='alert alert-'+(state==='ok'?'primary':'warning')+' py-2 '+(shopping?'mb-2':'small');"
                + "status.textContent=state==='ok'?'Android-Scanner wird geöffnet …':'Nativer Scanner ist nicht verfügbar. Kennung bitte manuell eingeben.';}"
                + "},true);"
                + "})();";
    }

    private static String deviceSourcesUiShim() {
        return "const deviceSources=document.getElementById('android-device-sources');"
                + "if(deviceSources&&location.href==='" + AndroidDeviceSourcePreview.PAGE + "'){"
                + "const state=deviceSources.querySelector('[data-device-source-status]');"
                + "const en=state.dataset.english==='1';"
                + "state.textContent=en?'Choose a source to view on this device.':'Wähle eine Quelle für die Vorschau auf diesem Gerät.';"
                + "deviceSources.querySelectorAll('[data-device-source]').forEach(button=>{"
                + "button.disabled=false;button.addEventListener('click',event=>{if(!event.isTrusted)return;"
                + "const csrf=document.querySelector('meta[name=csrf-token]')?.content||'';"
                + "const result=window.SimpleOfficeAndroid.openDeviceSource(bridgeToken,button.dataset.deviceSource,csrf,en);"
                + "if(result!=='pending')state.textContent=en?'The device preview is not available.':'Die Gerätevorschau ist nicht verfügbar.';"
                + "});});"
                + "deviceSources.querySelectorAll('[data-managed-source]').forEach(button=>{"
                + "const kind=button.dataset.managedSource;"
                + "button.disabled=kind==='calendar';button.addEventListener('click',event=>{if(!event.isTrusted)return;"
                + "const ids=kind==='calendar'?Array.from(deviceSources.querySelectorAll('[data-managed-calendar]:checked'),item=>({id:item.value,name:item.dataset.calendarLabel||item.value})):[];"
                + "const csrf=document.querySelector('meta[name=csrf-token]')?.content||'';"
                + "if(kind==='calendar'&&(ids.length===0||ids.length>"
                + AndroidManagedCalendarSelection.MAX_CALENDARS + "))return;"
                + "if(window.SimpleOfficeAndroid.syncManagedSource(bridgeToken,kind,csrf,JSON.stringify(ids))!=='pending')"
                + "{const target=deviceSources.querySelector('[data-managed-sync-status]');"
                + "if(target)target.textContent=en?'Android sync is not available.':'Android-Abgleich ist nicht verfügbar.';}"
                + "});});window.dispatchEvent(new Event('simpleoffice:device-sync-ready'));}";
    }

    private void showManagedSyncStatus(String text) {
        if (!isDeviceSourcePage()) return;
        webView.evaluateJavascript("(()=>{if(location.href!=="
                + JSONObject.quote(AndroidDeviceSourcePreview.PAGE) + ")return;"
                + "const status=document.querySelector('#android-device-sources [data-managed-sync-status]');"
                + "if(status)status.textContent=" + JSONObject.quote(text) + ";})();", null);
    }

    private static String googleDriveUiShim() {
        return "document.addEventListener('submit',function(event){"
                + "const form=event.target;if(!(form instanceof HTMLFormElement))return;let path='';"
                + "try{path=new URL(form.action,window.location.href).pathname;}catch(error){return;}"
                + "if(path!=='/settings/google-drive/connect'&&path!=='/settings/google-drive/sync')return;"
                + "event.preventDefault();event.stopImmediatePropagation();"
                + "const action=path.endsWith('/sync')?'sync':'connect';"
                + "const csrf=document.querySelector('meta[name=csrf-token]')?.content||'';"
                + "const root=document.getElementById('main-content')||document.querySelector('main')||document.body;"
                + "let notice=document.getElementById('android-google-drive-status');"
                + "if(!notice){notice=document.createElement('div');notice.id='android-google-drive-status';root.insertBefore(notice,root.firstChild);}"
                + "notice.className='alert alert-primary';notice.textContent='Google-Berechtigung wird auf Android geprüft …';"
                + "const result=String(window.SimpleOfficeAndroid.authorizeGoogleDrive(bridgeToken,action,csrf));"
                + "if(result!=='ok'){notice.className='alert alert-warning';notice.textContent=result==='busy'?'Eine Google-Autorisierung läuft bereits.':'Native Google-Autorisierung ist nicht verfügbar.';}"
                + "},true);";
    }

    private static String audioUiShim() {
        return "window.SimpleOfficeAndroidLiveAudio?.bind(window.SimpleOfficeNativeAudio);";
    }

    private static String webCapturePermission(String resource) {
        if (PermissionRequest.RESOURCE_VIDEO_CAPTURE.equals(resource)) {
            return Manifest.permission.CAMERA;
        }
        if (PermissionRequest.RESOURCE_AUDIO_CAPTURE.equals(resource)) {
            return Manifest.permission.RECORD_AUDIO;
        }
        return null;
    }

    private static boolean isTrustedLocalOrigin(Uri origin) {
        if (origin == null || !"http".equalsIgnoreCase(origin.getScheme())) return false;
        String host = origin.getHost();
        return ("127.0.0.1".equals(host) || "localhost".equals(host)) && origin.getPort() == 8765;
    }

    private static void finishWebPermissionRequest(PermissionRequest request, String[] resources) {
        try {
            if (resources != null) request.grant(resources);
            else request.deny();
        } catch (IllegalStateException ignored) {
            // WebView may have closed the originating document before its cancellation callback.
        }
    }

    @Override
    public void onRequestPermissionsResult(int requestCode, String[] permissions, int[] grantResults) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults);
        if (runtimeStartBlocked) return;
        if (requestCode == AndroidBroadcastSetup.NOTIFICATION_PERMISSION) {
            if (broadcastAudioSetup != null) broadcastAudioSetup.onNotificationPermission();
            return;
        }
        if (requestCode == AndroidBroadcastSetup.MICROPHONE_PERMISSION) {
            if (broadcastAudioSetup != null) broadcastAudioSetup.onMicrophonePermission();
            return;
        }
        if (requestCode == AndroidPhotoCapture.PERMISSION_REQUEST) {
            photoCapture.onPermissionResult(localPageVisible && webView != null
                    && AndroidPhotoCapture.isPhotoCapturePage(webView.getUrl()));
            return;
        }
        if (requestCode == AndroidSmsImportController.PERMISSION_REQUEST) {
            smsImport.onPermissionResult();
            return;
        }
        if (requestCode == AUDIO_PERMISSION_REQUEST) {
            handleAudioPermissionResult(grantResults);
            return;
        }
        if (requestCode == AndroidManagedSync.PERMISSION_REQUEST) {
            if (managedSync != null) managedSync.onPermissionResult();
            return;
        }
        if (requestCode == AndroidDeviceSourcePreview.PERMISSION_REQUEST) {
            if (deviceSourcePreview != null) deviceSourcePreview.onPermissionResult();
            return;
        }
        if (requestCode != WEB_CAPTURE_PERMISSION_REQUEST) return;
        boolean granted = grantResults.length > 0 && grantResults.length == permissions.length;
        for (int result : grantResults) {
            if (result != PackageManager.PERMISSION_GRANTED) granted = false;
        }
        webPermissionFlow.onPermissionResult(permissions, granted);
    }

    private void handleAudioPermissionResult(int[] grantResults) {
        PendingAudio requested = pendingAudio;
        pendingAudio = null;
        if (requested == null || webView == null || !AUDIO_STREAM_PAGE.equals(webView.getUrl())) return;
        boolean granted = grantResults.length > 0 && grantResults[0] == PackageManager.PERMISSION_GRANTED;
        if (granted) {
            String result = audioStreamer.startSender(requested.targets(), requested.bitrate());
            dispatchNativeAudioStatus(AndroidAudioStreamer.senderHint(result));
        } else {
            dispatchNativeAudioStatus("Mikrofonzugriff nicht erlaubt. Du kannst ihn in den Android-App-Einstellungen freigeben.");
        }
    }

    private void testLocalAudio() {
        if (webView == null || !localPageVisible || !AUDIO_STREAM_PAGE.equals(webView.getUrl())) return;
        if (audioTestTone != null) return;
        android.media.ToneGenerator tone = null;
        try {
            tone = new android.media.ToneGenerator(android.media.AudioManager.STREAM_MUSIC, 35);
            if (!tone.startTone(android.media.ToneGenerator.TONE_PROP_BEEP, 350)) {
                tone.release();
                dispatchNativeAudioStatus("Der lokale Testton konnte nicht abgespielt werden.");
                return;
            }
            audioTestTone = tone;
            android.media.ToneGenerator playing = tone;
            mainHandler.postDelayed(() -> {
                if (audioTestTone == playing) {
                    audioTestTone = null;
                    playing.release();
                }
            }, 550);
        } catch (RuntimeException failed) {
            if (tone != null) tone.release();
            dispatchNativeAudioStatus("Der lokale Testton konnte nicht abgespielt werden.");
        }
    }

    @Override
    protected void onActivityResult(int requestCode, int resultCode, Intent data) {
        if (runtimeStartBlocked) {
            super.onActivityResult(requestCode, resultCode, data);
            return;
        }
        if (requestCode == AndroidBroadcastSetup.PICK_CERT) {
            if (broadcastAudioSetup != null) broadcastAudioSetup.onCertificateResult(resultCode, data);
            return;
        }
        if (googleAuthorization != null && googleAuthorization.onActivityResult(requestCode, resultCode, data)) return;
        if (downloadHandler != null && downloadHandler.onActivityResult(requestCode, resultCode, data)) return;
        if (requestCode == LOCAL_FOLDER_REQUEST) {
            String replaceId = pendingLocalFolderId;
            String sourceOwner = pendingLocalFolderOwner;
            pendingLocalFolderOwner = "";
            pendingLocalFolderId = "";
            localFolderSelectionPending = false;
            if (resultCode != RESULT_OK || data == null) {
                dispatchLocalFolderResult("cancelled", "", "Ordnerauswahl abgebrochen.");
            } else if (isLocalFolderSourcePage(currentWebViewUrl) && sourceOwner.equals(localFolderOwner)) {
                try {
                    localFolderNames.clear();
                    String entry = localFolderRegistry.saveSelection(data, replaceId, sourceOwner);
                    dispatchLocalFolderResult("selected", entry, "Ordnerfreigabe gespeichert.");
                } catch (Exception error) {
                    dispatchLocalFolderResult("error", "", "Ordnerzugriff konnte nicht gespeichert werden.");
                }
            }
            return;
        }
        if (requestCode == FOLDER_IMPORT_REQUEST) {
            if (resultCode != RESULT_OK || data == null || data.getData() == null) {
                clearPendingFolderImportSelection();
                int queuedCount = queuedFolderImportCount();
                dispatchFolderImportUpdate(queuedCount > 0 ? "queued" : "cancelled",
                        queuedCount, AndroidFolderImportTask.MAX_TREES,
                        queuedCount > 0 ? queuedFolderMessage(queuedCount) : "Ordnerauswahl abgebrochen.");
                return;
            }
            if (pendingFolderImportEpoch != broadcastAudioPageEpoch || pendingFolderImportOwner.isEmpty()) {
                clearPendingFolderImportSelection();
                dispatchFolderQueueError("Ordnerauswahl ist nicht mehr mit der aktuellen Ansicht verbunden.");
                return;
            }
            Uri treeUri = data.getData();
            int grantFlags = data.getFlags() & Intent.FLAG_GRANT_READ_URI_PERMISSION;
            if (!"content".equalsIgnoreCase(treeUri.getScheme()) || grantFlags == 0) {
                clearPendingFolderImportSelection();
                dispatchFolderQueueError("Android hat keinen Lesezugriff auf den Ordner erteilt.");
                return;
            }
            boolean reauthorize;
            synchronized (queuedFolderImportUris) {
                boolean known = queuedFolderImportUris.contains(treeUri);
                if (queuedFolderImportResumePending && !known) {
                    clearPendingFolderImportSelection();
                    dispatchFolderQueueError(folderText("Für die Fortsetzung bitte denselben Ordner auswählen.", "Select the same folder to resume."));
                    return;
                }
                reauthorize = known && !hasPersistedReadGrant(treeUri);
                if (known && !reauthorize) {
                    clearPendingFolderImportSelection();
                    dispatchFolderImportUpdate("queued", queuedFolderImportUris.size(),
                            AndroidFolderImportTask.MAX_TREES, queuedFolderMessage(queuedFolderImportUris.size()));
                    return;
                }
                if (!reauthorize && queuedFolderImportUris.size() >= AndroidFolderImportTask.MAX_TREES) {
                    clearPendingFolderImportSelection();
                    dispatchFolderQueueError("Höchstens 20 Ordner pro Import auswählen.");
                    return;
                }
                if (!queuedFolderImportUris.isEmpty()
                        && (!sameCsrfToken(queuedFolderImportOwner, pendingFolderImportOwner)
                                || !sameCsrfToken(queuedFolderImportCsrf, pendingFolderImportCsrf))) {
                    clearPendingFolderImportSelection();
                    List<Uri> staleGrants = clearQueuedFolderImports();
                    releaseFolderImportGrants(staleGrants);
                    dispatchFolderImportUpdate("cancelled", 0, 0,
                            "Sitzung gewechselt; vorgemerkte Ordner wurden entfernt.");
                    return;
                }
            }
            boolean alreadyPersisted = hasPersistedReadGrant(treeUri);
            if (!alreadyPersisted) {
                if ((data.getFlags() & Intent.FLAG_GRANT_PERSISTABLE_URI_PERMISSION) == 0) {
                    clearPendingFolderImportSelection();
                    dispatchFolderQueueError("Dieser Ordneranbieter erlaubt keine wartende Ordnerauswahl.");
                    return;
                }
                try {
                    // Only record a grant after Android has actually persisted it.
                    // Otherwise a failed permission request leaves a phantom
                    // grant in the cleanup registry.
                    getContentResolver().takePersistableUriPermission(treeUri, grantFlags);
                    if (!hasPersistedReadGrant(treeUri)) {
                        throw new SecurityException("Persisted SAF read grant was not confirmed");
                    }
                    AndroidFolderImportGrantStore.record(this, treeUri);
                } catch (IllegalStateException | SecurityException error) {
                    AndroidFolderImportGrantStore.forget(this, treeUri);
                    clearPendingFolderImportSelection();
                    dispatchFolderQueueError("Android konnte die Ordnerfreigabe nicht speichern. Bitte Ordner erneut auswählen und Zugriff erlauben.");
                    return;
                }
            }
            synchronized (queuedFolderImportUris) {
                if (queuedFolderImportUris.isEmpty()) {
                    queuedFolderImportCsrf = pendingFolderImportCsrf;
                    queuedFolderImportOwner = pendingFolderImportOwner;
                    folderImportVerifiedEpoch = pendingFolderImportEpoch;
                    queuedFolderImportId = UUID.randomUUID().toString().replace("-", "");
                    queuedFolderImportResumePending = false;
                }
                if (!reauthorize) queuedFolderImportUris.add(treeUri);
                boolean addedOwnedGrant = !alreadyPersisted && !queuedFolderImportOwnedGrants.contains(treeUri);
                if (addedOwnedGrant) queuedFolderImportOwnedGrants.add(treeUri);
                try {
                    AndroidFolderImportGrantStore.saveResume(
                            this, queuedFolderImportUris, queuedFolderImportOwnedGrants,
                            queuedFolderImportId, queuedFolderImportOwner);
                } catch (IllegalArgumentException | IllegalStateException error) {
                    if (!reauthorize) queuedFolderImportUris.remove(treeUri);
                    if (addedOwnedGrant) queuedFolderImportOwnedGrants.remove(treeUri);
                    if (queuedFolderImportUris.isEmpty()) {
                        queuedFolderImportCsrf = "";
                        queuedFolderImportId = "";
                        queuedFolderImportOwner = "";
                        folderImportVerifiedEpoch = -1;
                        queuedFolderImportResumePending = false;
                        AndroidFolderImportGrantStore.clearResume(this);
                    }
                    if (!alreadyPersisted) {
                        releaseFolderImportGrants(java.util.Collections.singletonList(treeUri));
                    }
                    clearPendingFolderImportSelection();
                    dispatchFolderQueueError("Ordnerimport kann nicht für eine sichere Wiederaufnahme gespeichert werden.");
                    return;
                }
                clearPendingFolderImportSelection();
            }
            int queuedCount = queuedFolderImportCount();
            dispatchFolderImportUpdate("queued", queuedCount, AndroidFolderImportTask.MAX_TREES,
                    queuedFolderMessage(queuedCount));
            return;
        }
        if (requestCode == SCREEN_CAPTURE_REQUEST) {
            String generation = screenCapturePermissionGeneration;
            boolean requested = screenCapturePermissionPending;
            screenCapturePermissionPending = false;
            screenCapturePermissionGeneration = "";
            if (replacementRetiring || !requested || !screenCaptureGeneration.equals(generation)
                    || !ScreenCaptureService.listenerAttached(generation, screenCaptureAttachment)) return;
            if (resultCode != RESULT_OK || data == null) {
                dispatchNativeScreenEvent("cancelled", 0, 0, "", "Bildschirmfreigabe wurde nicht erlaubt.");
                return;
            }
            Intent service = ScreenCaptureService.startIntent(this, resultCode, data, generation);
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) startForegroundService(service);
            else startService(service);
            return;
        }
        if (requestCode == AndroidPhotoCapture.CAPTURE_REQUEST) {
            // Android delivers the result before onResume restores the visible page.
            photoCapture.recordActivityResult(resultCode);
            return;
        }
        if (requestCode == FILE_CHOOSER_REQUEST) {
            ValueCallback<Uri[]> callback = fileChooserCallback;
            fileChooserCallback = null;
            if (callback != null) {
                Uri[] selected = WebChromeClient.FileChooserParams.parseResult(resultCode, data);
                boolean trustedPage = !replacementRetiring && webView != null && isLocalUrl(webView.getUrl());
                callback.onReceiveValue(trustedPage ? selected : null);
            }
            return;
        }
        super.onActivityResult(requestCode, resultCode, data);
    }

    private void dispatchPdfRender(String requestId, String resultJson, String error) {
        if (webView == null || !localPageVisible) return;
        String id = JSONObject.quote(requestId == null ? "" : requestId);
        String detail;
        if (error == null || error.isEmpty()) {
            detail = "{requestId:" + id + ",ok:true,result:" + resultJson + "}";
        } else {
            detail = "{requestId:" + id + ",ok:false,error:" + JSONObject.quote(error) + "}";
        }
        webView.evaluateJavascript(
                "window.dispatchEvent(new CustomEvent('simpleoffice:pdf-render',{detail:" + detail + "}));",
                null);
    }

    private void dispatchLocalFolderResult(String state, String entryJson, String message) {
        JSONObject detail = new JSONObject();
        try {
            detail.put("state", state);
            detail.put("entry", entryJson == null || entryJson.isEmpty() ? JSONObject.NULL : new JSONObject(entryJson));
            detail.put("message", message == null ? "" : message);
        } catch (JSONException error) {
            pendingLocalFolderResult = "";
            return;
        }
        pendingLocalFolderResult = detail.toString();
        flushPendingLocalFolderResult();
    }

    private void dispatchFolderImportUpdate(String state, int completed, int total, String message) {
        mainHandler.post(() -> {
            boolean finished = "done".equals(state) || "error".equals(state) || "cancelled".equals(state);
            if (finished) {
                folderImportTask = null;
                folderImportSelectionPending = false;
                queuedFolderImportId = "";
                queuedFolderImportOwner = "";
                folderImportVerifiedEpoch = -1;
                queuedFolderImportResumePending = false;
                AndroidFolderImportGrantStore.clearResume(this);
            }
            if (webView == null || !localPageVisible || !isLocalUrl(webView.getUrl())) return;
            String detail = "{state:" + JSONObject.quote(state == null ? "error" : state)
                    + ",completed:" + Math.max(0, completed)
                    + ",total:" + Math.max(0, total)
                    + ",message:" + JSONObject.quote(message == null ? "" : message) + "}";
            webView.evaluateJavascript(
                    "window.dispatchEvent(new CustomEvent('simpleoffice:folder-import',{detail:" + detail + "}));",
                    null);
            if ("done".equals(state)) {
                mainHandler.postDelayed(() -> {
                    if (webView != null && isDocumentsUploadPage(webView.getUrl())) {
                        webView.loadUrl(localUrl("/documents"));
                    }
                }, 700);
            }
        });
    }

    private int queuedFolderImportCount() {
        AndroidFolderImportTask task = folderImportTask;
        if (task != null && (task.isPrepared() || task.isRunning() || task.isRetryPending())) {
            return task.getTreeCount();
        }
        synchronized (queuedFolderImportUris) {
            return queuedFolderImportUris.size();
        }
    }

    private static boolean sameCsrfToken(String left, String right) {
        if (left == null || right == null) return false;
        return MessageDigest.isEqual(
                left.getBytes(StandardCharsets.UTF_8), right.getBytes(StandardCharsets.UTF_8));
    }

    private List<Uri> clearQueuedFolderImports() {
        synchronized (queuedFolderImportUris) {
            List<Uri> owned = new ArrayList<>(queuedFolderImportOwnedGrants);
            queuedFolderImportUris.clear();
            queuedFolderImportOwnedGrants.clear();
            queuedFolderImportCsrf = "";
            queuedFolderImportId = "";
            queuedFolderImportOwner = "";
            folderImportVerifiedEpoch = -1;
            queuedFolderImportResumePending = false;
            AndroidFolderImportGrantStore.clearResume(this);
            return owned;
        }
    }

    private String folderText(String de, String en) { return folderImportEnglish ? en : de; }

    private String queuedFolderMessage(int count) {
        if (queuedFolderImportResumePending) {
            synchronized (queuedFolderImportUris) {
                if (queuedFolderImportUris.stream().anyMatch(uri -> !hasPersistedReadGrant(uri))) {
                    return count + folderText(" Ordner wiederhergestellt. Fehlende Freigaben durch erneute Auswahl desselben Ordners ergänzen.", " folders restored. Grant missing access by selecting the same folder again.");
                }
            }
            return count + folderText(" Ordner aus einem unterbrochenen Import wiederhergestellt. Zum sicheren Fortsetzen erneut prüfen.", " folders restored from an interrupted import. Check again to resume safely.");
        }
        return count + folderText(" Ordner vorgemerkt. Weitere Ordner hinzufügen oder Import starten.", " folders queued. Add more folders or start the import.");
    }

    private void clearPendingFolderImportSelection() {
        synchronized (queuedFolderImportUris) {
            folderImportSelectionPending = false;
            pendingFolderImportCsrf = "";
            pendingFolderImportOwner = "";
            pendingFolderImportEpoch = -1;
        }
    }

    private AndroidBroadcastOwnerClient.FolderImportOwner verifyFolderImportOwner(String token, String csrf, long epoch) {
        try {
            return AndroidBroadcastOwnerGate.PROCESS.confirm(
                    () -> folderImportBridgeAllowed(token) && broadcastAudioPageEpoch == epoch,
                    () -> CookieManager.getInstance().getCookie(LOCAL_URL), csrf,
                    AndroidBroadcastOwnerClient::lookupFolderImport);
        } catch (IOException error) {
            return null;
        }
    }

    private boolean folderImportOwnerVisible() {
        return queuedFolderImportOwner.isEmpty() || folderImportVerifiedEpoch == broadcastAudioPageEpoch;
    }

    private void dispatchFolderQueueError(String message) {
        int count = queuedFolderImportCount();
        dispatchFolderImportUpdate(count > 0 ? "queued" : "error", count,
                AndroidFolderImportTask.MAX_TREES,
                count > 0 ? message + " " + queuedFolderMessage(count) : message);
    }

    private void releaseFolderImportGrants(List<Uri> uris) {
        for (Uri uri : uris) {
            AndroidFolderImportGrantStore.releaseOwnedReadGrant(this, uri);
        }
    }

    private boolean hasPersistedReadGrant(Uri uri) {
        for (android.content.UriPermission permission : getContentResolver().getPersistedUriPermissions()) {
            if (uri.equals(permission.getUri()) && permission.isReadPermission()) return true;
        }
        return false;
    }

    private void flushPendingLocalFolderResult() {
        String detail = pendingLocalFolderResult;
        if (detail.isEmpty() || webView == null || !localPageVisible) return;
        if (!isLocalFolderSourcePage(webView.getUrl())) {
            pendingLocalFolderResult = "";
            return;
        }
        pendingLocalFolderResult = "";
        webView.evaluateJavascript(
                "window.dispatchEvent(new CustomEvent('simpleoffice:local-folder-result',{detail:JSON.parse("
                        + JSONObject.quote(detail) + ")}));",
                null);
    }

    private final class NativeBridge {
        @JavascriptInterface
        public void saveAcousticMedia(String token, String mime, String encoded) {
            if (!acousticMediaPage(token) || encoded == null || encoded.length() > 21848) return;
            mainHandler.post(() -> {
                if (acousticMediaPage(token) && downloadHandler != null) {
                    downloadHandler.beginAcousticMedia(mime, encoded);
                }
            });
        }

        @JavascriptInterface
        public String beginAcousticStream(String token, String mime, int size, String hash) {
            AndroidDownloadHandler handler = downloadHandler;
            long epoch = broadcastAudioPageEpoch;
            if (!acousticMediaPage(token) || handler == null) return "";
            String id = handler.beginAcousticStream(mime, size, hash);
            if (epoch != broadcastAudioPageEpoch || !acousticMediaPage(token)) {
                handler.cancelAcousticStream(id);
                return "";
            }
            return id;
        }

        @JavascriptInterface
        public boolean appendAcousticStream(String token, String id, int offset, String encoded) {
            AndroidDownloadHandler handler = downloadHandler;
            return acousticMediaPage(token) && handler != null && handler.appendAcousticStream(id, offset, encoded);
        }

        @JavascriptInterface
        public boolean finishAcousticStream(String token, String id) {
            AndroidDownloadHandler handler = downloadHandler;
            long epoch = broadcastAudioPageEpoch;
            if (!acousticMediaPage(token) || handler == null || !handler.completeAcousticStream(id)) return false;
            if (!mainHandler.post(() -> {
                if (epoch == broadcastAudioPageEpoch && acousticMediaPage(token) && handler == downloadHandler) {
                    handler.presentAcousticStream(id);
                } else handler.cancelAcousticStream(id);
            })) {
                handler.cancelAcousticStream(id);
                return false;
            }
            return true;
        }

        @JavascriptInterface
        public void cancelAcousticStream(String token, String id) {
            AndroidDownloadHandler handler = downloadHandler;
            if (acousticMediaPage(token) && handler != null) handler.cancelAcousticStream(id);
        }

        @JavascriptInterface
        public String requestMotion(String bridgeToken, String nonce, String kind, String csrf) {
            return requestMotionInternal(bridgeToken, nonce, kind, csrf, 0);
        }

        @JavascriptInterface
        public String requestMotionHoldingScreen(String token, String nonce, String kind, String csrf, int series) {
            if (series <= 0) return "blocked";
            return requestMotionInternal(token, nonce, kind, csrf, series);
        }

        @JavascriptInterface
        public void releaseMotionScreen(String token, String nonce, int series) {
            if (!bridgeAllowed(token) || !AndroidMotionPage.URL.equals(currentWebViewUrl)
                    || nonce == null || nonce.length() != 36 || series <= 0) return;
            mainHandler.post(() -> {
                if (bridgeAllowed(token) && motionPage != null) motionPage.releaseScreen(nonce, series);
            });
        }

        private String requestMotionInternal(String bridgeToken, String nonce, String kind, String csrf, int series) {
            if (!bridgeAllowed(bridgeToken) || !AndroidMotionPage.URL.equals(currentWebViewUrl)
                    || nonce == null || nonce.length() != 36
                    || kind == null || kind.length() > 24 || AndroidMotionSample.Kind.byKey(kind) == null
                    || !AndroidDeviceSourcePreview.isCsrf(csrf)) return "blocked";
            mainHandler.post(() -> {
                if (bridgeAllowed(bridgeToken) && motionPage != null) motionPage.requested(nonce, kind, csrf, series);
            });
            return "pending";
        }

        @JavascriptInterface
        public String syncManagedSource(String token, String source, String csrf, String selected) {
            if (!bridgeAllowed(token) || !deviceSourcePageReady
                    || !AndroidDeviceSourcePreview.isPage(currentWebViewUrl)) return "blocked";
            if (!("contacts".equals(source) || "calendar".equals(source))
                    || !AndroidDeviceSourcePreview.isCsrf(csrf) || selected == null
                    || selected.length() > AndroidManagedCalendarSelection.MAX_JSON_CHARS) {
                return "invalid";
            }
            mainHandler.post(() -> {
                if (managedSync != null && isDeviceSourcePage()) {
                    managedSync.open(source, csrf, webView.getSettings().getUserAgentString(), selected);
                }
            });
            return "pending";
        }

        @JavascriptInterface
        public String openDeviceSource(String token, String source, String csrf, boolean english) {
            final boolean importing = "calendar-import".equals(source) || "contacts-import".equals(source);
            AndroidDeviceSourcePreview.Source selected = "calendar-import".equals(source)
                    ? AndroidDeviceSourcePreview.Source.CALENDAR : "contacts-import".equals(source)
                    ? AndroidDeviceSourcePreview.Source.CONTACTS : AndroidDeviceSourcePreview.Source.parse(source);
            if (!bridgeAllowed(token) || !deviceSourcePageReady
                    || !AndroidDeviceSourcePreview.isPage(currentWebViewUrl)) return "blocked";
            if (selected == null || !AndroidDeviceSourcePreview.isCsrf(csrf)) return "invalid";
            mainHandler.post(() -> {
                if (deviceSourcePreview != null && isDeviceSourcePage()) {
                    deviceSourcePreview.open(selected, csrf, webView.getSettings().getUserAgentString(), english, importing);
                }
            });
            return "pending";
        }

        @JavascriptInterface
        public String requestPdfRender(String token, String requestId, String url, int page, int width) {
            if (!bridgeAllowed(token)) return "blocked";
            String id = requestId == null ? "" : requestId.trim();
            if (!id.matches("[A-Za-z0-9_-]{8,80}")) return "invalid";
            if (!pdfRenderSlots.tryAcquire()) return "busy";
            try {
                executor.execute(() -> {
                    try {
                        String result = AndroidPdfRenderer.render(getCacheDir(), url, page, width);
                        mainHandler.post(() -> dispatchPdfRender(id, result, ""));
                    } catch (Exception error) {
                        String safe = error instanceof SecurityException ? "PDF-Zugriff wurde blockiert."
                                : error instanceof IllegalArgumentException ? "PDF-Seite oder Dateigröße ist ungültig."
                                : "PDF konnte nicht gerendert werden.";
                        mainHandler.post(() -> dispatchPdfRender(id, "{}", safe));
                    } finally {
                        pdfRenderSlots.release();
                    }
                });
            } catch (RuntimeException error) {
                pdfRenderSlots.release();
                return "unavailable";
            }
            return "ok";
        }

        @JavascriptInterface
        public String openOfflineSpeechSettings(String token, String nonce) {
            if (!offlineSpeechSettingsAllowed(token, nonce)) return "blocked";
            mainHandler.post(() -> openOfflineSpeechSettingsUi(token, nonce));
            return "pending";
        }

        @JavascriptInterface
        public String openCastSettings(String token) {
            if (!bridgeAllowed(token)) return "blocked";
            Intent intent = new Intent(Settings.ACTION_CAST_SETTINGS);
            if (intent.resolveActivity(getPackageManager()) == null) return "unavailable";
            mainHandler.post(() -> startActivity(intent));
            return "ok";
        }

        @JavascriptInterface
        public String startScreenCapture(String token) {
            String generation = screenCaptureGeneration;
            if (!bridgeAllowed(token) || !ScreenCaptureService.listenerAttached(
                    generation, screenCaptureAttachment)) return "blocked";
            if (screenCapturePermissionPending || !ScreenCaptureService.captureQuiescent()) return "busy";
            MediaProjectionManager manager = getSystemService(MediaProjectionManager.class);
            if (manager == null) return "unavailable";
            screenCapturePermissionGeneration = generation;
            screenCapturePermissionPending = true;
            mainHandler.post(() -> {
                if (!bridgeAllowed(token) || !ScreenCaptureService.listenerAttached(generation, screenCaptureAttachment)
                        || !generation.equals(screenCapturePermissionGeneration)) {
                    screenCapturePermissionPending = false;
                    screenCapturePermissionGeneration = "";
                    return;
                }
                startActivityForResult(manager.createScreenCaptureIntent(), SCREEN_CAPTURE_REQUEST);
            });
            return "permission";
        }

        @JavascriptInterface
        public String stopScreenCapture(String token) {
            String generation = screenCaptureGeneration;
            if (!bridgeAllowed(token) || !ScreenCaptureService.listenerAttached(
                    generation, screenCaptureAttachment)) return "blocked";
            // Ignore a pending consent result; don't open another prompt before it returns.
            screenCapturePermissionGeneration = "";
            mainHandler.post(() -> startService(ScreenCaptureService.stopIntent(MainActivity.this, generation)));
            return "ok";
        }

        @JavascriptInterface
        public String startNfcScan(String token, String requestId) {
            if (!bridgeAllowed(token) || !isNfcInventoryPage(currentWebViewUrl)
                    || !validNfcRequestId(requestId)) return "blocked";
            if (nfcAdapter == null) return "unavailable";
            if (!nfcAdapter.isEnabled()) return "disabled";
            long epoch = nfcPageEpoch;
            mainHandler.post(() -> {
                if (epoch == nfcPageEpoch) beginNfcScan(requestId);
            });
            return "ok";
        }

        @JavascriptInterface
        public void stopNfcScan(String token, String requestId) {
            if (!bridgeAllowed(token) || !validNfcRequestId(requestId)) return;
            mainHandler.post(() -> {
                if (requestId.equals(nfcRequestId)) stopNfcReader();
            });
        }

        @JavascriptInterface
        public String startBarcodeScan(String token) {
            if (!bridgeAllowed(token)) return "blocked";
            mainHandler.post(MainActivity.this::beginBarcodeScan);
            return "ok";
        }

        @JavascriptInterface
        public boolean bindLocalFolderSource(String token, String owner) {
            if (!bridgeAllowed(token) || !localFolderPageReady || !isLocalFolderSourcePage(currentWebViewUrl)
                    || !AndroidLocalFolderRegistry.validOwner(owner)) return false;
            if (!owner.equals(localFolderOwner) && localFolderNames != null) localFolderNames.clear();
            localFolderOwner = owner;
            return true;
        }

        @JavascriptInterface
        public void managePcFolder(String token, String id) {
            if (!localFolderBridgeAllowed(token) || id == null || !id.matches("[0-9a-f-]{36}")) return;
            String owner = localFolderOwner;
            runOnUiThread(() -> pcFolderConsent.manage(id, owner,
                    () -> currentLocalFolderOwner(owner) && bridgeAllowed(token)));
        }

        @JavascriptInterface
        public String scanLocalFolderNames(String token, String id, String requestId) {
            if (!localFolderBridgeAllowed(token) || localFolderNames == null) return "blocked";
            return localFolderNames.scan(id, localFolderOwner, requestId) ? "pending" : "invalid";
        }

        @JavascriptInterface
        public String openLocalFolderName(String token, String id, String requestId) {
            if (!localFolderBridgeAllowed(token) || localFolderNames == null) return "blocked";
            return localFolderNames.open(id, localFolderOwner, requestId);
        }

        @JavascriptInterface
        public void clearLocalFolderNames(String token) {
            if (localFolderBridgeAllowed(token) && localFolderNames != null) localFolderNames.clear();
        }

        @JavascriptInterface
        public String localFolders(String token) {
            if (!localFolderBridgeAllowed(token) || localFolderRegistry == null) return "[]";
            try {
                return localFolderRegistry.listJson(localFolderOwner);
            } catch (IllegalStateException error) {
                return "[]";
            }
        }

        @JavascriptInterface
        public String chooseLocalFolder(String token, String existingId) {
            if (!localFolderBridgeAllowed(token) || localFolderRegistry == null) return "blocked";
            String folderId = existingId == null ? "" : existingId.trim();
            if (!folderId.isEmpty() && !folderId.matches("[0-9a-fA-F-]{36}")) return "invalid";
            if (localFolderSelectionPending) return "busy";
            localFolderSelectionPending = true;
            pendingLocalFolderId = folderId;
            pendingLocalFolderOwner = localFolderOwner;
            mainHandler.post(() -> {
                Intent picker = new Intent(Intent.ACTION_OPEN_DOCUMENT_TREE)
                        .addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION
                                    | Intent.FLAG_GRANT_PERSISTABLE_URI_PERMISSION
                                | Intent.FLAG_GRANT_PREFIX_URI_PERMISSION);
                if (!folderId.isEmpty() && Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                    try {
                        picker.putExtra(DocumentsContract.EXTRA_INITIAL_URI, localFolderRegistry.treeUriForImport(folderId, localFolderOwner));
                    } catch (SecurityException | IllegalArgumentException ignored) {
                        // The old grant may have been revoked; still allow a fresh selection.
                    }
                }
                try {
                    startActivityForResult(picker, LOCAL_FOLDER_REQUEST);
                } catch (ActivityNotFoundException | SecurityException error) {
                    pendingLocalFolderId = "";
                    pendingLocalFolderOwner = "";
                    localFolderSelectionPending = false;
                    dispatchLocalFolderResult("unavailable", "", "Android-Ordnerauswahl ist nicht verfügbar.");
                }
            });
            return "pending";
        }

        @JavascriptInterface
        public String renameLocalFolder(String token, String id, String name, String description) {
            if (!localFolderBridgeAllowed(token) || localFolderRegistry == null) return "blocked";
            try {
                return localFolderRegistry.rename(id, name, description, localFolderOwner);
            } catch (IllegalArgumentException | IllegalStateException | JSONException error) {
                return "error";
            }
        }

        @JavascriptInterface
        public String removeLocalFolder(String token, String id) {
            if (!localFolderBridgeAllowed(token) || localFolderRegistry == null) return "blocked";
            try {
                if (!localFolderRegistry.remove(id, localFolderOwner)) return "not-found";
                if (localFolderNames != null) localFolderNames.clear();
                return "ok";
            } catch (IllegalArgumentException error) {
                return "invalid";
            }
        }

        @JavascriptInterface
        public String checkLocalFolder(String token, String id) {
            if (!localFolderBridgeAllowed(token) || localFolderRegistry == null) return "{}";
            try {
                return localFolderRegistry.check(id, localFolderOwner);
            } catch (IllegalArgumentException | JSONException error) {
                return "{}";
            }
        }

        @JavascriptInterface
        public String prepareLocalFolderImport(String token, String id) {
            if (!localFolderBridgeAllowed(token) || localFolderRegistry == null) return "blocked";
            if (Build.VERSION.SDK_INT < Build.VERSION_CODES.O) return "initial-folder-unsupported";
            try {
                pendingLocalFolderImportUri = localFolderRegistry.treeUriForImport(id, localFolderOwner);
                return "ready";
            } catch (IllegalArgumentException error) {
                return "not-found";
            } catch (SecurityException error) {
                return "permission-revoked";
            }
        }

        @JavascriptInterface
        public void checkFolderImportPageOwner(String token, String csrf, boolean english) {
            if (!folderImportBridgeAllowed(token) || !AndroidDeviceSourcePreview.isCsrf(csrf)) return;
            folderImportEnglish = english;
            AndroidFolderImportTask task = folderImportTask;
            if (folderImportOwnerVisible()) {
                if (task != null && task.matchesCsrf(csrf)) task.setEnglish(english);
                return;
            }
            if (queuedFolderImportOwner.isEmpty()) return;
            long epoch = broadcastAudioPageEpoch;
            var owner = verifyFolderImportOwner(token, csrf, epoch);
            if (owner == null) return;
            synchronized (queuedFolderImportUris) {
                if (epoch == broadcastAudioPageEpoch && owner.matches(queuedFolderImportOwner)) {
                    folderImportVerifiedEpoch = epoch;
                    if (task != null && task == folderImportTask && task.matchesCsrf(csrf)) task.setEnglish(english);
                }
            }
        }

        @JavascriptInterface
        public String addFolderToImportQueue(String token, String csrfToken) {
            if (!folderImportBridgeAllowed(token)) return "blocked";
            String csrf = csrfToken == null ? "" : csrfToken.trim();
            if (csrf.length() < 32 || csrf.length() > 256) return "invalid";
            AndroidFolderImportTask activeTask = folderImportTask;
            if (activeTask != null) {
                if (activeTask.matchesCsrf(csrf)) return "busy";
                return activeTask.cancel() ? "session-changed" : "finishing";
            }
            long epoch = broadcastAudioPageEpoch;
            var owner = verifyFolderImportOwner(token, csrf, epoch);
            if (owner == null) return "blocked";
            List<Uri> staleGrants = null;
            synchronized (queuedFolderImportUris) {
                if (epoch != broadcastAudioPageEpoch || !folderImportBridgeAllowed(token)) return "blocked";
                if (folderImportSelectionPending || folderImportTask != null) return "busy";
                boolean sameOwner = owner.matches(queuedFolderImportOwner);
                if (sameOwner && queuedFolderImportResumePending) {
                    queuedFolderImportCsrf = csrf;
                    folderImportVerifiedEpoch = epoch;
                }
                if (!queuedFolderImportUris.isEmpty()
                        && (!sameOwner || !sameCsrfToken(queuedFolderImportCsrf, csrf))) {
                    staleGrants = clearQueuedFolderImports();
                } else {
                    if (MainActivity.this.queuedFolderImportCount() >= AndroidFolderImportTask.MAX_TREES
                            && !(queuedFolderImportResumePending && queuedFolderImportUris.stream()
                                    .anyMatch(uri -> !hasPersistedReadGrant(uri)))) return "limit";
                    pendingFolderImportCsrf = csrf;
                    pendingFolderImportOwner = owner.id();
                    pendingFolderImportEpoch = epoch;
                    folderImportSelectionPending = true;
                }
            }
            if (staleGrants != null) {
                releaseFolderImportGrants(staleGrants);
                dispatchFolderImportUpdate("cancelled", 0, 0,
                        "Sitzung gewechselt; vorgemerkte Ordner wurden entfernt.");
                return "session-changed";
            }
            mainHandler.post(() -> {
                if (epoch != broadcastAudioPageEpoch || !folderImportBridgeAllowed(token)) {
                    clearPendingFolderImportSelection();
                    return;
                }
                Intent picker = new Intent(Intent.ACTION_OPEN_DOCUMENT_TREE)
                        .addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION
                                | Intent.FLAG_GRANT_PERSISTABLE_URI_PERMISSION
                                | Intent.FLAG_GRANT_PREFIX_URI_PERMISSION);
                try {
                    startActivityForResult(picker, FOLDER_IMPORT_REQUEST);
                } catch (ActivityNotFoundException | SecurityException error) {
                    clearPendingFolderImportSelection();
                    dispatchFolderQueueError("Android-Ordnerauswahl ist nicht verfügbar.");
                }
            });
            return "pending";
        }

        @JavascriptInterface
        public int queuedFolderImportCount(String token) {
            return folderImportBridgeAllowed(token) && folderImportOwnerVisible()
                    ? MainActivity.this.queuedFolderImportCount() : 0;
        }

        @JavascriptInterface
        public String folderImportQueueMessage(String token) {
            if (!folderImportBridgeAllowed(token) || !folderImportOwnerVisible()) return "";
            int count = MainActivity.this.queuedFolderImportCount();
            AndroidFolderImportTask task = folderImportTask;
            if (task != null && task.isRetryPending()) {
                return folderText("Import unterbrochen. ", "Import interrupted. ") + task.getCurrentMessage();
            }
            if (task != null && task.isRunning()) return task.getCurrentMessage();
            return count > 0 ? MainActivity.this.queuedFolderMessage(count) : "";
        }

        @JavascriptInterface
        public boolean folderImportPrepared(String token) {
            AndroidFolderImportTask task = folderImportTask;
            return folderImportBridgeAllowed(token) && folderImportOwnerVisible() && task != null && task.isPrepared();
        }

        @JavascriptInterface
        public boolean folderImportRetryPending(String token) {
            AndroidFolderImportTask task = folderImportTask;
            return folderImportBridgeAllowed(token) && !queuedFolderImportOwner.isEmpty()
                    && folderImportOwnerVisible() && task != null && task == folderImportTask && task.isRetryPending();
        }

        @JavascriptInterface
        public boolean folderImportRunning(String token) {
            AndroidFolderImportTask task = folderImportTask;
            return folderImportBridgeAllowed(token) && folderImportOwnerVisible() && task != null && task.isRunning();
        }

        @JavascriptInterface
        public String folderImportPreview(String token) {
            AndroidFolderImportTask task = folderImportTask;
            return folderImportBridgeAllowed(token) && folderImportOwnerVisible() && task != null ? task.getPreviewMessage() : "";
        }

        @JavascriptInterface
        public String startFolderImport(String token, String csrfToken, String maxBytesValue, String stageLimitValue, boolean english) {
            if (!folderImportBridgeAllowed(token)) return "blocked";
            String csrf = csrfToken == null ? "" : csrfToken.trim();
            if (csrf.length() < 32 || csrf.length() > 256) return "invalid";
            long maxBytes, stageLimit;
            try {
                maxBytes = Long.parseLong(maxBytesValue == null ? "" : maxBytesValue);
                stageLimit = Long.parseLong(stageLimitValue == null ? "-1" : stageLimitValue);
            } catch (NumberFormatException error) {
                return "invalid";
            }
            if (maxBytes <= 0 || maxBytes > 4L * 1024 * 1024 * 1024
                    || !FolderStagedTransfer.validLimit(stageLimit)) return "invalid";
            long epoch = broadcastAudioPageEpoch;
            var owner = verifyFolderImportOwner(token, csrf, epoch);
            if (owner == null || epoch != broadcastAudioPageEpoch) return "blocked";
            folderImportEnglish = english;
            AndroidFolderImportTask preparedTask = folderImportTask;
            if (preparedTask != null) {
                if (!owner.matches(queuedFolderImportOwner) || !preparedTask.matchesCsrf(csrf)) {
                    return preparedTask.cancel() ? "session-changed" : "finishing";
                }
                if (!preparedTask.matchesStageLimit(stageLimit)) return "blocked";
                preparedTask.setEnglish(english);
                if (!preparedTask.confirm()) return "busy";
                try {
                    executor.execute(preparedTask);
                    return "pending";
                } catch (RuntimeException error) {
                    preparedTask.cancel();
                    return "unavailable";
                }
            }
            List<Uri> staleGrants = null;
            AndroidFolderImportTask task = null;
            synchronized (queuedFolderImportUris) {
                if (epoch != broadcastAudioPageEpoch || !folderImportBridgeAllowed(token)) return "blocked";
                if (folderImportSelectionPending || folderImportTask != null) return "busy";
                if (queuedFolderImportUris.isEmpty()) return "empty";
                boolean sameOwner = owner.matches(queuedFolderImportOwner);
                if (sameOwner && queuedFolderImportResumePending) {
                    queuedFolderImportCsrf = csrf;
                    folderImportVerifiedEpoch = epoch;
                }
                if (!sameOwner || !sameCsrfToken(queuedFolderImportCsrf, csrf)) {
                    staleGrants = clearQueuedFolderImports();
                } else {
                    if (queuedFolderImportUris.stream().anyMatch(uri -> !hasPersistedReadGrant(uri))) {
                        dispatchFolderQueueError(folderText("Bitte fehlende Freigaben durch Auswahl desselben Ordners erneuern.", "Renew missing access by selecting the same folder again."));
                        return "blocked";
                    }
                    List<Uri> trees = new ArrayList<>(queuedFolderImportUris);
                    List<Uri> ownedGrants = new ArrayList<>(queuedFolderImportOwnedGrants);
                    String importId = queuedFolderImportId;
                    task = new AndroidFolderImportTask(
                            MainActivity.this, trees, ownedGrants, csrf, importId, maxBytes, stageLimit, owner.id(), english,
                            MainActivity.this::dispatchFolderImportUpdate);
                    if (!folderImportRetirement.track(task)) return "busy";
                    queuedFolderImportUris.clear();
                    queuedFolderImportOwnedGrants.clear();
                    queuedFolderImportCsrf = "";
                    folderImportTask = task;
                }
            }
            if (staleGrants != null) {
                releaseFolderImportGrants(staleGrants);
                dispatchFolderImportUpdate("cancelled", 0, 0,
                        "Sitzung gewechselt; vorgemerkte Ordner wurden entfernt.");
                return "session-changed";
            }
            if (task == null) return "empty";
            try {
                executor.execute(task);
            } catch (RuntimeException error) {
                synchronized (queuedFolderImportUris) {
                    if (folderImportTask == task) folderImportTask = null;
                }
                // The tracked task owns its grants and terminal feedback. If
                // retirement already paused it, preserve its resume data instead
                // of releasing grants or posting another stale callback here.
                task.cancel();
                return "unavailable";
            }
            return "pending";
        }

        @JavascriptInterface
        public String cancelFolderImport(String token) {
            if (!folderImportBridgeAllowed(token) || !folderImportOwnerVisible()) return "blocked";
            AndroidFolderImportTask task = folderImportTask;
            if (task != null) {
                return task.cancelWithCleanup(executor) ? "ok" : "finishing";
            }
            if (folderImportSelectionPending) return "busy";
            List<Uri> ownedGrants;
            boolean restoredQueue;
            synchronized (queuedFolderImportUris) {
                if (queuedFolderImportUris.isEmpty()) return "idle";
                restoredQueue = queuedFolderImportResumePending;
                queuedFolderImportUris.clear();
                ownedGrants = new ArrayList<>(queuedFolderImportOwnedGrants);
                queuedFolderImportOwnedGrants.clear();
                queuedFolderImportCsrf = "";
                queuedFolderImportId = "";
                queuedFolderImportOwner = "";
                folderImportVerifiedEpoch = -1;
                queuedFolderImportResumePending = false;
                AndroidFolderImportGrantStore.clearResume(MainActivity.this);
            }
            releaseFolderImportGrants(ownedGrants);
            dispatchFolderImportUpdate("cancelled", 0, 0, restoredQueue
                    ? folderText("Lokale Fortsetzung verworfen. Unbestätigte Server-Zwischenstände laufen gegebenenfalls ab.", "Local resume data discarded. Unconfirmed server uploads may expire.")
                    : folderText("Vorgemerkte Ordner wurden entfernt.", "Queued folders removed."));
            return "ok";
        }

        @JavascriptInterface
        public String authorizeGoogleDrive(String token, String action, String csrfToken) {
            if (!bridgeAllowed(token)) return "blocked";
            String normalizedAction = action == null ? "" : action.trim().toLowerCase(Locale.ROOT);
            String csrf = csrfToken == null ? "" : csrfToken.trim();
            if (!("connect".equals(normalizedAction) || "sync".equals(normalizedAction))) return "invalid";
            if (csrf.length() < 32 || csrf.length() > 256 || googleAuthorization == null) return "invalid";
            mainHandler.post(() -> googleAuthorization.authorize(normalizedAction, csrf));
            return "ok";
        }

        @JavascriptInterface
        public String bindOfflineOwner(String token, String owner) {
            if (!bridgeAllowed(token) || offlineWorksetStore == null) return "blocked";
            return offlineWorksetStore.bindOwner(owner);
        }

        @JavascriptInterface
        public String unbindOfflineOwner(String token) {
            if (!bridgeAllowed(token) || offlineWorksetStore == null) return "blocked";
            offlineWorksetStore.unbindOwner();
            return "ok";
        }

        @JavascriptInterface
        public String offlineStatus(String token) {
            return bridgeAllowed(token) && offlineWorksetStore != null
                    ? offlineWorksetStore.statusJson()
                    : "{\"enabled\":false,\"error\":\"blocked\"}";
        }

        @JavascriptInterface
        public String cacheOfflineItem(
                String token,
                String itemId,
                String kind,
                String version,
                String payload,
                long retentionSeconds,
                String workset) {
            if (!bridgeAllowed(token) || offlineWorksetStore == null) return "blocked";
            return offlineWorksetStore.cacheItem(itemId, kind, version, payload, retentionSeconds, workset);
        }

        @JavascriptInterface
        public String offlineItems(String token) {
            if (!bridgeAllowed(token) || offlineWorksetStore == null) return "[]";
            return offlineWorksetStore.itemsJson();
        }

        @JavascriptInterface
        public String readOfflineItem(String token, String itemId, String kind) {
            if (!bridgeAllowed(token) || offlineWorksetStore == null) return "{\"status\":\"blocked\"}";
            return offlineWorksetStore.readItem(itemId, kind);
        }

        @JavascriptInterface
        public String removeOfflineItem(String token, String itemId, String kind) {
            if (!bridgeAllowed(token) || offlineWorksetStore == null) return "blocked";
            return offlineWorksetStore.removeItem(itemId, kind);
        }

        @JavascriptInterface
        public String enqueueOfflineMutation(
                String token, String mutationType, String targetId, String baseVersion, String payload) {
            if (!bridgeAllowed(token) || offlineWorksetStore == null) return "blocked";
            return offlineWorksetStore.enqueueMutation(mutationType, targetId, baseVersion, payload);
        }

        @JavascriptInterface
        public String offlineOutbox(String token) {
            if (!bridgeAllowed(token) || offlineWorksetStore == null) return "[]";
            return offlineWorksetStore.outboxJson();
        }

        @JavascriptInterface
        public String acknowledgeOfflineMutation(String token, String operationId, String resultStatus) {
            if (!bridgeAllowed(token) || offlineWorksetStore == null) return "blocked";
            return offlineWorksetStore.acknowledgeMutation(operationId, resultStatus);
        }

        @JavascriptInterface
        public String clearOfflineData(String token) {
            if (!bridgeAllowed(token) || offlineWorksetStore == null) return "blocked";
            return offlineWorksetStore.clear();
        }

        @JavascriptInterface
        public String switchOfflineAccount(String token) {
            if (!bridgeAllowed(token) || offlineWorksetStore == null) return "blocked";
            String cleared = offlineWorksetStore.clearForAccountSwitch();
            if (!"ok".equals(cleared)) return cleared;
            boolean identityCleared = getSharedPreferences(
                    "simpleoffice-android-identity", MODE_PRIVATE).edit().clear().commit();
            if (!identityCleared) return "identity-error";
            AndroidBroadcastOwnerGate.PROCESS.clear();
            AndroidBroadcastReceiveService.stopLocally(MainActivity.this);
            mainHandler.post(() -> {
                CookieManager cookies = CookieManager.getInstance();
                cookies.removeAllCookies(removed -> {
                    cookies.flush();
                    startActivity(new Intent(MainActivity.this, BootstrapActivity.class));
                    finish();
                });
            });
            return "ok";
        }

        @JavascriptInterface
        public String audioStatus(String token) {
            return bridgeAllowed(token)
                    ? audioStreamer.statusJson(audioBridgeAllowed(token))
                    : "{\"platform\":\"blocked\"}";
        }

        @JavascriptInterface
        public boolean protectedAudioReceiverAvailable(String token) {
            return Build.VERSION.SDK_INT >= 29 && audioBridgeAllowed(token)
                    && AndroidBroadcastOwnerGate.PROCESS.available();
        }

        @JavascriptInterface
        public String openProtectedAudioReceiver(String token, String csrf) {
            if (!protectedAudioReceiverAvailable(token) || !AndroidDeviceSourcePreview.isCsrf(csrf)) return "blocked";
            if (audioStreamer.manualModeActive() || pendingAudio != null) return "manual-active";
            long epoch = broadcastAudioPageEpoch;
            mainHandler.post(() -> {
                if (!audioBridgeAllowed(token) || broadcastAudioPageEpoch != epoch || audioStreamer.manualModeActive()
                        || !hasWindowFocus() || isFinishing() || isDestroyed()) return;
                if (broadcastAudioSetup != null) broadcastAudioSetup.cancel();
                broadcastAudioSetup = new AndroidBroadcastSetup(MainActivity.this,
                        () -> broadcastAudioPageEpoch == epoch && nativeBridgeToken.equals(token)
                                && AUDIO_STREAM_PAGE.equals(currentWebViewUrl) && !audioStreamer.manualModeActive(),
                        () -> audioBridgeAllowed(token), csrf);
                broadcastAudioSetup.open();
            });
            return "ok";
        }

        @JavascriptInterface
        public String startAudioSender(String token, String targetsJson, int bitrateKbps) {
            if (!audioBridgeAllowed(token)) return "blocked";
            if (AndroidBroadcastReceiveService.activeLocally() || AndroidBroadcastTalk.activeLocally()) return "protected-active";
            try {
                if (!AndroidAudioStreamer.opusEncoderAvailable()) return "unsupported";
                if (!AndroidAudioStreamer.hasValidTargets(targetsJson)) return "invalid-target";
                if (checkSelfPermission(Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED) {
                    if (pendingAudio != null) return "permission";
                    PendingAudio requested = new PendingAudio(targetsJson, Math.max(16, Math.min(bitrateKbps, 256)));
                    pendingAudio = requested;
                    mainHandler.post(() -> {
                        if (pendingAudio != requested) return;
                        if (!audioBridgeAllowed(token)) { pendingAudio = null; return; }
                        try {
                            requestPermissions(new String[]{Manifest.permission.RECORD_AUDIO}, AUDIO_PERMISSION_REQUEST);
                        } catch (RuntimeException unavailable) {
                            pendingAudio = null;
                            dispatchNativeAudioStatus("Android konnte die Mikrofonfreigabe nicht öffnen.");
                        }
                    });
                    return "permission";
                }
                return audioStreamer.startSender(targetsJson, bitrateKbps);
            } catch (RuntimeException error) {
                return "runtime-error";
            }
        }

        @JavascriptInterface
        public String playLocalAudioTest(String token) {
            if (!audioBridgeAllowed(token)) return "blocked";
            mainHandler.post(() -> testLocalAudio());
            return "ok";
        }

        @JavascriptInterface
        public String stopAudioSender(String token) {
            if (!audioBridgeAllowed(token)) return "blocked";
            pendingAudio = null;
            audioStreamer.stopSender();
            dispatchNativeAudioStatus("");
            return "ok";
        }

        @JavascriptInterface
        public String startAudioReceiver(String token, int port) {
            if (!audioBridgeAllowed(token)) return "blocked";
            if (AndroidBroadcastReceiveService.activeLocally() || AndroidBroadcastTalk.activeLocally()) return "protected-active";
            try {
                return audioStreamer.startReceiver(port);
            } catch (RuntimeException error) {
                dispatchNativeAudioStatus("Android-Audioempfang konnte nicht gestartet werden.");
                return "runtime-error";
            }
        }

        @JavascriptInterface
        public String stopAudioReceiver(String token) {
            if (!audioBridgeAllowed(token)) return "blocked";
            audioStreamer.stopReceiver();
            dispatchNativeAudioStatus("");
            return "ok";
        }
    }

    private boolean acousticMediaPage(String token) {
        return acousticPageReady && bridgeAllowed(token) && isAcousticMediaUrl(currentWebViewUrl);
    }

    private static boolean isAcousticMediaUrl(String url) {
        if (!isLocalUrl(url)) return false;
        String path = Uri.parse(url).getPath();
        return "/quick-share".equals(path) || "/quick-share/".equals(path);
    }

    private void retireAcousticPage() {
        acousticPageReady = false;
        if (downloadHandler != null) downloadHandler.cancelAcousticPage();
    }

    private boolean audioBridgeAllowed(String token) {
        return bridgeAllowed(token) && AUDIO_STREAM_PAGE.equals(currentWebViewUrl);
    }

    static AndroidFolderImportRetirements.State retiredFolderImportState() {
        return retiredFolderImports.state();
    }

    private boolean bridgeAllowed(String token) {
        return !replacementRetiring && nativeBridgeToken.equals(token) && localPageVisible;
    }

    /** Called only by the explicit authenticated launcher replacement preflight, on main. */
    protected final void prepareForSessionReplacement() {
        if (replacementRetiring) return;
        replacementRetiring = true;
        retireAcousticPage();
        broadcastAudioPageEpoch++;
        localPageVisible = false;
        screenCapturePermissionGeneration = "";
        ScreenCaptureService.detachListener(screenCaptureAttachment);
        if (webView != null) {
            webView.setVisibility(View.GONE);
            webView.onPause();
            webView.pauseTimers();
        }
        if (status != null) {
            status.setText(R.string.startup_replacement_previous_locked);
            status.setVisibility(View.VISIBLE);
        }
        if (progress != null) progress.setVisibility(View.GONE);
        retiredFolderImports.record(folderImportRetirement);
        // Provider stream.close() can block. Seal the old task set now, pause
        // it off main, and await its exact owner callback before auth reset.
        folderImportRetirement.retireAsync(mainHandler::post, action -> {
            Thread worker = new Thread(action, "SimpleOfficeFolderRetirement");
            worker.start();
        });
    }

    protected final ExecutorService replacementExecutor() { return executor; }

    protected final AndroidFolderImportTeardown.OwnerQueue replacementOwnerQueue() { return mainHandler::post; }

    protected final void blockRuntimeStart() { runtimeStartBlocked = true; }

    private boolean isDeviceSourcePage() {
        return deviceSourcePageReady && localPageVisible && webView != null
                && AndroidDeviceSourcePreview.isPage(webView.getUrl());
    }

    private boolean folderImportBridgeAllowed(String token) {
        // WebView.getUrl() throws on the JavaScript bridge worker thread.
        // Read the last main-frame URL cached by WebViewClient instead.
        return bridgeAllowed(token) && webView != null && isDocumentsUploadPage(currentWebViewUrl);
    }

    private void dispatchNativeScreenEvent(String state, int width, int height, String data, String message) {
        dispatchNativeScreenEvent(state, width, height, data, message, () -> true);
    }

    private void dispatchNativeScreenEvent(String state, int width, int height, String data, String message,
                                           java.util.function.BooleanSupplier stillCurrent) {
        mainHandler.post(() -> {
            if (!stillCurrent.getAsBoolean() || !ScreenCaptureService.listenerAttached(
                    screenCaptureGeneration, screenCaptureAttachment)
                    || webView == null || !isLocalUrl(webView.getUrl())) return;
            webView.evaluateJavascript("window.dispatchEvent(new CustomEvent('simpleoffice:native-screen',{detail:{state:"
                    + JSONObject.quote(state) + ",width:" + width + ",height:" + height + ",data:"
                    + JSONObject.quote(data == null ? "" : data) + ",message:"
                    + JSONObject.quote(message == null ? "" : message) + "}}));", null);
        });
    }

    private void handleGoogleAuthorizationResult(String action, String result) {
        if (webView == null || !isLocalUrl(webView.getUrl())
                || !"/settings/google-drive".equals(Uri.parse(webView.getUrl()).getPath())) return;
        String statusResult;
        if ("connected".equals(result) || "synced".equals(result)
                || "cancelled".equals(result) || "unavailable".equals(result)
                || "denied".equals(result) || "offline".equals(result) || "configuration".equals(result)
                || "play-services".equals(result)) {
            statusResult = result;
        } else {
            statusResult = "error";
        }
        webView.loadUrl(localUrl("/settings/google-drive?android=" + statusResult));
    }

    private void dispatchNativeAudioStatus(String message) {
        mainHandler.post(() -> {
            if (webView == null || !isLocalUrl(webView.getUrl())) return;
            String statusJson = JSONObject.quote(audioStreamer.statusJson(AUDIO_STREAM_PAGE.equals(webView.getUrl())));
            String messageJson = JSONObject.quote(message == null ? "" : message);
            webView.evaluateJavascript(
                    "window.dispatchEvent(new CustomEvent('simpleoffice:native-audio-status',{detail:{status:JSON.parse("
                            + statusJson + "),message:" + messageJson + "}}));",
                    null);
        });
    }

    private void beginBarcodeScan() {
        if (!localPageVisible || webView == null) return;
        GmsBarcodeScanner scanner = GmsBarcodeScanning.getClient(this);
        scanner.startScan()
                .addOnSuccessListener(barcode -> dispatchBarcodeResult(barcode.getRawValue()))
                .addOnCanceledListener(() -> dispatchBarcodeStatus("cancelled"))
                .addOnFailureListener(error -> dispatchBarcodeStatus("error"));
    }

    private void dispatchBarcodeResult(String value) {
        String clean = value == null ? "" : value.trim();
        if (clean.isEmpty()) {
            dispatchBarcodeStatus("empty");
            return;
        }
        mainHandler.post(() -> {
            if (webView == null || !localPageVisible || !isLocalUrl(webView.getUrl())) {
                pendingBarcodeResult = clean;
                pendingBarcodeStatus = null;
                return;
            }
            applyBarcodeToPage(clean);
        });
    }

    private void applyBarcodeToPage(String clean) {
        if (webView == null || !localPageVisible || !isLocalUrl(webView.getUrl())) return;
        String quoted = JSONObject.quote(clean);
        String script = "(function(value){"
                + "const shopping=document.getElementById('shopping-barcode');"
                + "const barcode=shopping||document.getElementById('barcode');if(!barcode)return;"
                + "barcode.value=value;barcode.dispatchEvent(new Event('input',{bubbles:true}));barcode.dispatchEvent(new Event('change',{bubbles:true}));"
                + "if(shopping){const status=document.getElementById('shopping-scan-status');if(status){status.className='alert alert-success py-2 mb-2';status.textContent='Barcode erkannt: '+value;}return;}"
                + "const compact=String(value).replace(/[^0-9Xx]/g,'').toUpperCase();"
                + "const likely=compact.length===10||(compact.length===13&&/^97[89]/.test(compact));"
                + "const isbn=document.getElementById('isbn');"
                + "if(likely&&isbn){isbn.value=value;isbn.dispatchEvent(new Event('input',{bubbles:true}));const lookup=document.getElementById('lookup-book');if(lookup)lookup.click();}"
                + "else{barcode.dispatchEvent(new Event('blur'));const status=document.getElementById('scan-status');if(status){status.className='alert alert-success py-2 small';status.textContent='Barcode erkannt: '+value;}}"
                + "})(" + quoted + ");";
        webView.evaluateJavascript(script, null);
    }

    private void dispatchBarcodeStatus(String state) {
        mainHandler.post(() -> {
            if (webView == null || !localPageVisible || !isLocalUrl(webView.getUrl())) {
                pendingBarcodeStatus = state;
                return;
            }
            applyBarcodeStatusToPage(state);
        });
    }

    private void applyBarcodeStatusToPage(String state) {
        if (webView == null || !localPageVisible || !isLocalUrl(webView.getUrl())) return;
        String quoted = JSONObject.quote(state);
        String script = "(function(state){const shopping=!!document.getElementById('shopping-barcode');"
                + "const status=document.getElementById(shopping?'shopping-scan-status':'scan-status');if(!status)return;"
                + "if(state==='cancelled'){status.className='alert alert-secondary py-2 '+(shopping?'mb-2':'small');status.textContent='Barcode-Scan abgebrochen.';}"
                + "else{status.className='alert alert-warning py-2 '+(shopping?'mb-2':'small');status.textContent='Barcode konnte nicht gelesen werden. Kennung kann manuell eingetragen werden.';}"
                + "})(" + quoted + ");";
        webView.evaluateJavascript(script, null);
    }

    private void flushPendingBarcodeResult() {
        if (!localPageVisible || webView == null || !isLocalUrl(webView.getUrl())) return;
        String result = pendingBarcodeResult;
        String state = pendingBarcodeStatus;
        pendingBarcodeResult = null;
        pendingBarcodeStatus = null;
        if (result != null) applyBarcodeToPage(result);
        else if (state != null) applyBarcodeStatusToPage(state);
    }

    private static boolean validNfcRequestId(String id) {
        return id != null && id.length() <= 48 && id.matches("inventory-[a-z0-9]+-[a-z0-9]+");
    }

    private static boolean isNfcInventoryPage(String url) {
        if (!isLocalUrl(url)) return false;
        String path = Uri.parse(url).getPath();
        return "/inventory".equals(path) || "/inventory/".equals(path);
    }

    private void beginNfcScan(String requestId) {
        if (!nfcResumed || !localPageVisible || mainFrameLoadFailed || webView == null
                || !isNfcInventoryPage(webView.getUrl())) return;
        stopNfcReader();
        if (nfcAdapter == null || !nfcAdapter.isEnabled()) {
            dispatchNfcResult(requestId, nfcAdapter == null ? "unavailable" : "disabled", "");
            return;
        }
        int flags = NfcAdapter.FLAG_READER_NFC_A | NfcAdapter.FLAG_READER_NFC_B
                | NfcAdapter.FLAG_READER_NFC_F | NfcAdapter.FLAG_READER_NFC_V
                | NfcAdapter.FLAG_READER_NFC_BARCODE | NfcAdapter.FLAG_READER_SKIP_NDEF_CHECK;
        nfcRequestId = requestId;
        nfcTimeout = () -> finishNfcScan(requestId, "timeout", "");
        mainHandler.postDelayed(nfcTimeout, 15_000);
        try {
            nfcAdapter.enableReaderMode(this, tag -> handleNfcTag(requestId, tag), flags, null);
        } catch (IllegalStateException | UnsupportedOperationException | SecurityException error) {
            finishNfcScan(requestId, "failed", "");
        }
    }

    private void handleNfcTag(String requestId, Tag tag) {
        String serial = toHex(tag == null ? null : tag.getId());
        mainHandler.post(() -> finishNfcScan(requestId, serial.isEmpty() ? "no-id" : "ok", serial));
    }

    private void finishNfcScan(String requestId, String state, String serial) {
        if (!requestId.equals(nfcRequestId)) return;
        stopNfcReader();
        dispatchNfcResult(requestId, state, serial);
    }

    private void dispatchNfcResult(String requestId, String state, String serial) {
        if (webView == null || !localPageVisible || !isNfcInventoryPage(webView.getUrl())) return;
        webView.evaluateJavascript("window.dispatchEvent(new CustomEvent('simpleoffice:nfc',{detail:{requestId:"
                + JSONObject.quote(requestId) + ",state:" + JSONObject.quote(state)
                + ",serial:" + JSONObject.quote(serial) + "}}));", null);
    }

    private void stopNfcReader() {
        if (nfcTimeout != null) mainHandler.removeCallbacks(nfcTimeout);
        nfcTimeout = null;
        boolean active = !nfcRequestId.isEmpty();
        nfcRequestId = "";
        if (nfcAdapter != null && active) {
            try {
                nfcAdapter.disableReaderMode(this);
            } catch (IllegalStateException | UnsupportedOperationException ignored) {
                // A stopped Activity can no longer own reader mode.
            }
        }
    }

    private static String toHex(byte[] bytes) {
        if (bytes == null || bytes.length == 0 || bytes.length > 32) return "";
        char[] alphabet = "0123456789ABCDEF".toCharArray();
        char[] result = new char[bytes.length * 2];
        for (int index = 0; index < bytes.length; index++) {
            int value = bytes[index] & 0xff;
            result[index * 2] = alphabet[value >>> 4];
            result[index * 2 + 1] = alphabet[value & 0x0f];
        }
        return new String(result);
    }

    private static boolean isLocalFolderSourcePage(String url) {
        return isLocalUrl(url) && "/documents/local-storage".equals(Uri.parse(url).getPath());
    }

    private boolean localFolderBridgeAllowed(String token) {
        return bridgeAllowed(token) && localFolderPageReady && isLocalFolderSourcePage(currentWebViewUrl)
                && AndroidLocalFolderRegistry.validOwner(localFolderOwner);
    }

    private boolean currentLocalFolderOwner(String owner) {
        return webView != null && localPageVisible && localFolderPageReady && isLocalFolderSourcePage(webView.getUrl())
                && AndroidLocalFolderRegistry.validOwner(owner) && owner.equals(localFolderOwner);
    }

    private void publishLocalFolderNames(String id, String owner, String state, JSONArray files, boolean limited) {
        mainHandler.post(() -> {
            if (!currentLocalFolderOwner(owner)) return;
            webView.evaluateJavascript("window.dispatchEvent(new CustomEvent('simpleoffice:folder-names',{detail:{id:"
                    + JSONObject.quote(id) + ",status:" + JSONObject.quote(state) + ",limited:" + limited
                    + ",files:JSON.parse(" + JSONObject.quote(files.toString()) + ")}}));", null);
        });
    }

    private void openLocalFolderDocument(String id, String owner, String state, Uri uri, String mime) {
        mainHandler.post(() -> {
            if (!currentLocalFolderOwner(owner)) return;
            String result = state;
            if ("ready".equals(result) && uri != null) {
                if (localFolderNames == null || !localFolderNames.consumePreparedOpen(id, owner)) {
                    result = "permission_revoked";
                } else {
                    try {
                        Intent target = new Intent(Intent.ACTION_VIEW).setDataAndType(uri, mime)
                                .addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION);
                        target.setClipData(android.content.ClipData.newRawUri("Selected document", uri));
                        startActivity(Intent.createChooser(target, null));
                        result = "chooser";
                    } catch (ActivityNotFoundException | SecurityException notAvailable) {
                        result = "unavailable";
                    }
                }
            }
            webView.evaluateJavascript("window.dispatchEvent(new CustomEvent('simpleoffice:folder-open',{detail:{id:"
                    + JSONObject.quote(id) + ",status:" + JSONObject.quote(result) + "}}));", null);
        });
    }

    private static boolean isLocalUrl(String value) {
        try {
            Uri uri = Uri.parse(value);
            String host = uri.getHost();
            return "http".equalsIgnoreCase(uri.getScheme())
                    && ("127.0.0.1".equals(host) || "localhost".equals(host))
                    && uri.getPort() == 8765;
        } catch (Exception error) {
            return false;
        }
    }

    private void showStatus(String message, boolean showProgress) {
        mainHandler.post(() -> {
            if (status != null) {
                status.setText(message);
                status.setVisibility(View.VISIBLE);
            }
            if (progress != null) progress.setVisibility(showProgress ? View.VISIBLE : View.GONE);
        });
    }

    private void syncRuntimeAssets(File runtimeRoot) throws IOException {
        SharedPreferences preferences = getSharedPreferences(RUNTIME_PREFS, MODE_PRIVATE);
        int installedVersion = preferences.getInt(RUNTIME_VERSION, -1);
        if (installedVersion == BuildConfig.VERSION_CODE && runtimeRoot.isDirectory()) return;
        showStatus(getString(R.string.startup_assets), true);
        copyAssetTree(getAssets(), "simpleoffice", runtimeRoot);
        preferences.edit().putInt(RUNTIME_VERSION, BuildConfig.VERSION_CODE).apply();
    }

    private void prepareAndStartBackend() {
        String startupPhase = "ASSETS";
        try {
            File runtimeRoot = new File(getFilesDir(), "simpleoffice-runtime");
            syncRuntimeAssets(runtimeRoot);
            startupPhase = "PYTHON";
            showStatus(getString(R.string.startup_python), true);
            AndroidSmsDeviceImport.initialize(this);
            if (!Python.isStarted()) Python.start(new AndroidPlatform(this));
            Python python = Python.getInstance();
            PyObject module = python.getModule("android_runtime");
            module.callAttr(
                    "start",
                    runtimeRoot.getAbsolutePath(),
                    BuildConfig.ERROR_REPORT_URL,
                    "",
                    "",
                    AndroidLanNetwork.localIpv4Addresses(),
                    false,
                    getApplicationInfo().nativeLibraryDir);
            startupPhase = "BACKEND";
            showStatus(getString(R.string.startup_backend), true);
            waitForBackend();
            mainHandler.post(() -> {
                if (webView == null || isDestroyed()) return;
                bundledBackendReady = true;
                if (offlineSpeechResumed) setEmbeddedSftpForeground(true);
                if (offlineSpeechResumed) AndroidOfflineSpeech.onResume(offlineSpeechOwner, getApplicationContext());
                Bundle state = pendingWebState;
                pendingWebState = null;
                if (!intentRouter.hasPendingNavigation()
                        && state != null && webView.restoreState(state) != null) return;
                webView.loadUrl(LOCAL_URL);
            });
        } catch (Exception error) {
            showStatus(getString(R.string.startup_failed, startupPhase, BuildConfig.VERSION_NAME), false);
        }
    }

    private final String sftpLifecycleOwner = java.util.UUID.randomUUID().toString();

    private void setEmbeddedSftpForeground(boolean foreground) {
        if (!bundledBackendReady || !Python.isStarted()) return;
        try {
            Python.getInstance().getModule("android_runtime")
                    .callAttr("set_sftp_foreground", sftpLifecycleOwner, foreground);
        } catch (RuntimeException error) {
            android.util.Log.w("SimpleOffice", "Embedded SFTP lifecycle update failed");
        }
    }

    protected final void syncLanAddressesToBackend() {
        if (!Python.isStarted() || executor.isShutdown()) return;
        try {
            executor.execute(() -> {
                try {
                    Python.getInstance()
                            .getModule("android_runtime")
                            .callAttr("set_lan_addresses", AndroidLanNetwork.localIpv4Addresses());
                } catch (RuntimeException ignored) {
                    // Discovery still has the normal socket-based fallback.
                }
            });
        } catch (RuntimeException ignored) {
            // Activity shutdown may race with a late Android network callback.
        }
    }

    private void waitForBackend() throws Exception {
        long deadline = System.currentTimeMillis() + 45000;
        Exception lastError = null;
        while (System.currentTimeMillis() < deadline) {
            if (Thread.currentThread().isInterrupted()) {
                throw new InterruptedException("Backend-Prüfung wurde abgebrochen");
            }
            HttpURLConnection connection = null;
            try {
                connection = (HttpURLConnection) new URL(LOCAL_URL).openConnection();
                connection.setConnectTimeout(800);
                connection.setReadTimeout(800);
                connection.setInstanceFollowRedirects(false);
                connection.setUseCaches(false);
                connection.setRequestProperty("Connection", "close");
                int statusCode = connection.getResponseCode();
                if (AndroidBackendReadiness.isReady(statusCode, connection.getHeaderField("Location"))) return;
                lastError = new IOException("HTTP " + statusCode);
            } catch (Exception error) {
                lastError = error;
            } finally {
                if (connection != null) connection.disconnect();
            }
            Thread.sleep(250);
        }
        String detail = lastError == null ? "" : ": " + lastError.getClass().getSimpleName()
                + (lastError.getMessage() == null ? "" : " - " + lastError.getMessage());
        throw new IllegalStateException("Lokales Python-Backend antwortet nicht" + detail, lastError);
    }

    private static void copyAssetTree(AssetManager assets, String assetPath, File target) throws IOException {
        String[] children = assets.list(assetPath);
        if (children != null && children.length > 0) {
            if (!target.exists() && !target.mkdirs() && !target.isDirectory()) {
                throw new IOException("Verzeichnis kann nicht erstellt werden: " + target);
            }
            for (String child : children) {
                copyAssetTree(assets, assetPath + "/" + child, new File(target, child));
            }
            return;
        }
        File parent = target.getParentFile();
        if (parent != null && !parent.exists() && !parent.mkdirs() && !parent.isDirectory()) {
            throw new IOException("Verzeichnis kann nicht erstellt werden: " + parent);
        }
        try (InputStream input = assets.open(assetPath);
             FileOutputStream output = new FileOutputStream(target, false)) {
            byte[] buffer = new byte[64 * 1024];
            int read;
            while ((read = input.read(buffer)) >= 0) output.write(buffer, 0, read);
        }
    }

    @Override
    protected void onPause() {
        if (runtimeStartBlocked) {
            super.onPause();
            return;
        }
        setEmbeddedSftpForeground(false);
        if (broadcastAudioSetup != null) broadcastAudioSetup.pauseTransmission();
        motionResumed = false;
        if (motionPage != null) motionPage.clear();
        if (webView != null && bundledBackendReady && !mainFrameLoadFailed && isLocalUrl(webView.getUrl())) {
            webView.evaluateJavascript("window.dispatchEvent(new Event('simpleoffice:speech-stop'));", null);
        }
        offlineSpeechResumed = false;
        nfcResumed = false;
        nfcPageEpoch++;
        AndroidOfflineSpeech.onPause(offlineSpeechOwner);
        intakeBarcode.setResumed(false);
        smsImport.setResumed(false);
        // The Android permission dialog may pause this Activity before delivering its result.
        webPermissionFlow.setResumed(false);
        if (deviceSourcePreview != null) deviceSourcePreview.onPause();
        if (managedSync != null) managedSync.onPause();
        localPageVisible = false;
        if (pcFolderConsent != null) pcFolderConsent.stop();
        if (localFolderNames != null) localFolderNames.clear();
        stopNfcReader();
        if (webView != null) {
            webView.onPause();
            webView.pauseTimers();
        }
        super.onPause();
    }

    @Override
    protected void onResume() {
        super.onResume();
        if (runtimeStartBlocked || replacementRetiring) {
            localPageVisible = false;
            if (webView != null) webView.setVisibility(View.GONE);
            return;
        }
        setEmbeddedSftpForeground(true);
        motionResumed = true;
        offlineSpeechResumed = true;
        nfcResumed = true;
        if (bundledBackendReady) AndroidOfflineSpeech.onResume(offlineSpeechOwner, getApplicationContext());
        if (webView != null) {
            webView.resumeTimers();
            webView.onResume();
            localPageVisible = isLocalUrl(webView.getUrl());
            if (isLocalFolderSourcePage(webView.getUrl())) {
                webView.evaluateJavascript("window.dispatchEvent(new Event('simpleoffice:folder-source-resume'));", null);
            }
            flushPendingLocalFolderResult();
            if (localPageVisible) {
                if (navigateToPendingIntent(webView, webView.getUrl())) {
                    photoCapture.cancel();
                    webPermissionFlow.denyPending();
                } else {
                    photoCapture.deliverOnResume(bundledBackendReady && !mainFrameLoadFailed
                            && AndroidPhotoCapture.isPhotoCapturePage(webView.getUrl()));
                    flushPendingBarcodeResult();
                    if (bundledBackendReady && !mainFrameLoadFailed) {
                        bindOfflineSpeechSettings(webView, webView.getUrl());
                        if (motionPage != null) motionPage.bind(webView, webView.getUrl(), nativeBridgeToken);
                    }
                    injectPendingShareUi(webView, webView.getUrl());
                }
            } else {
                photoCapture.cancel();
            }
        }
        intakeBarcode.setResumed(true);
        smsImport.setResumed(true);
        webPermissionFlow.setResumed(true);
        if (deviceSourcePreview != null) deviceSourcePreview.onResume();
        if (managedSync != null) managedSync.onResume();
        if (broadcastAudioSetup != null) broadcastAudioSetup.foregroundReturned();
    }

    @Override
    public void onWindowFocusChanged(boolean hasFocus) {
        super.onWindowFocusChanged(hasFocus);
        if (hasFocus && broadcastAudioSetup != null) broadcastAudioSetup.foregroundReturned();
    }

    @Override
    protected void onStop() {
        if (runtimeStartBlocked) {
            super.onStop();
            return;
        }
        setEmbeddedSftpForeground(false);
        if (broadcastAudioSetup != null) broadcastAudioSetup.pauseTransmission();
        AndroidOfflineSpeech.onStop(offlineSpeechOwner);
        webPermissionFlow.denyPending();
        super.onStop();
    }

    @Override
    protected void onSaveInstanceState(Bundle outState) {
        if (webView != null) webView.saveState(outState);
        super.onSaveInstanceState(outState);
    }

    @Override
    public void onBackPressed() {
        if (webView != null && webView.canGoBack()) webView.goBack();
        else super.onBackPressed();
    }

    @Override
    protected void onDestroy() {
        if (runtimeStartBlocked) {
            executor.shutdownNow();
            super.onDestroy();
            return;
        }
        broadcastAudioPageEpoch++;
        // Keep the process barrier even when terminal UI feedback has already
        // cleared folderImportTask or Android recreates this Activity.
        retiredFolderImports.record(folderImportRetirement);
        folderImportRetirement.retire(mainHandler::post);
        if (broadcastAudioSetup != null) broadcastAudioSetup.cancel();
        broadcastAudioSetup = null;
        motionResumed = false;
        if (motionPage != null) motionPage.close();
        if (smsShareDialog != null) smsShareDialog.dismiss();
        offlineSpeechResumed = false;
        offlineSpeechSettingsNonce = "";
        AndroidOfflineSpeech.onStop(offlineSpeechOwner);
        bundledBackendReady = false;
        intakeBarcode.close();
        smsImport.close();
        AndroidFolderImportTask activeFolderImport = folderImportTask;
        boolean canStopExecutorImmediately = activeFolderImport == null
                || activeFolderImport.pauseForActivityDestroy();
        synchronized (queuedFolderImportUris) {
            queuedFolderImportUris.clear();
            queuedFolderImportOwnedGrants.clear();
            queuedFolderImportCsrf = "";
            queuedFolderImportId = "";
            queuedFolderImportOwner = "";
            folderImportVerifiedEpoch = -1;
            queuedFolderImportResumePending = false;
            clearPendingFolderImportSelection();
        }
        ScreenCaptureService.detachListener(screenCaptureAttachment);
        localPageVisible = false;
        stopNfcReader();
        webPermissionFlow.denyPending();
        pendingAudio = null;
        if (audioTestTone != null) { audioTestTone.release(); audioTestTone = null; }
        audioStreamer.stopAll();
        pendingBarcodeResult = null;
        pendingBarcodeStatus = null;
        if (fileChooserCallback != null) {
            fileChooserCallback.onReceiveValue(null);
            fileChooserCallback = null;
        }
        if (photoCapture != null) photoCapture.cancel();
        if (managedSync != null) { managedSync.close(); managedSync = null; }
        if (deviceSourcePreview != null) {
            deviceSourcePreview.close();
            deviceSourcePreview = null;
        }
        if (googleAuthorization != null) {
            googleAuthorization.close();
            googleAuthorization = null;
        }
        if (downloadHandler != null) {
            downloadHandler.close();
            downloadHandler = null;
        }
        if (webView != null) {
            webView.removeJavascriptInterface("SimpleOfficeAndroid");
            webView.stopLoading();
            webView.removeAllViews();
            webView.destroy();
            webView = null;
        }
        if (canStopExecutorImmediately) executor.shutdownNow();
        else executor.shutdown();
        if (localFolderNames != null) localFolderNames.close();
        if (pcFolderConsent != null) pcFolderConsent.stop();
        super.onDestroy();
    }
}
