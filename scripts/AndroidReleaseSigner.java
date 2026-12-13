import com.android.apksigner.ApkSignerTool;
import java.nio.file.Files;
import java.nio.file.LinkOption;
import java.nio.file.Path;
import java.nio.file.attribute.PosixFilePermissions;

/** Keep the keystore path and alias out of OS-visible arguments. */
class AndroidReleaseSigner {
    public static void main(String[] args) throws Exception {
        if (args.length != 2) throw new IllegalArgumentException("Expected aligned APK and output path");
        for (String name : new String[]{"ANDROID_KEYSTORE_PATH", "ANDROID_KEYSTORE_PASSWORD",
                                       "ANDROID_KEY_ALIAS", "ANDROID_KEY_PASSWORD"}) {
            String value = System.getenv(name);
            if (value == null || value.isEmpty()) throw new IllegalArgumentException("Missing " + name);
        }
        Path store = Path.of(System.getenv("ANDROID_KEYSTORE_PATH"));
        if (!Files.isRegularFile(store, LinkOption.NOFOLLOW_LINKS)
                || !Files.getPosixFilePermissions(store, LinkOption.NOFOLLOW_LINKS)
                         .equals(PosixFilePermissions.fromString("rw-------"))) {
            throw new IllegalArgumentException("Expected a private 0600 Android keystore file");
        }
        ApkSignerTool.main(new String[]{"sign", "--ks", store.toString(),
            "--ks-key-alias", System.getenv("ANDROID_KEY_ALIAS"),
            "--ks-pass", "env:ANDROID_KEYSTORE_PASSWORD", "--key-pass", "env:ANDROID_KEY_PASSWORD",
            "--min-sdk-version", "24", "--v1-signing-enabled", "false", "--v2-signing-enabled", "true",
            "--v3-signing-enabled", "true", "--v4-signing-enabled", "false", "--out", args[1], args[0]});
    }
}
