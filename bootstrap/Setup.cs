using System;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.IO.Compression;
using System.Net;
using System.Net.Http;
using System.Reflection;
using System.Security.Cryptography;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using System.Threading.Tasks;
using System.Web.Script.Serialization;
using System.Windows.Forms;

namespace AudioMeterSetup {
    public class Config {
        public string manifest_url { get; set; }
        public string release_repository { get; set; }
        public string rsa_public_key_xml { get; set; }
    }
    public class Envelope {
        public string payload { get; set; }
        public string signature { get; set; }
    }
    public class Manifest {
        public string product { get; set; }
        public string version { get; set; }
        public string url { get; set; }
        public string sha256 { get; set; }
        public long size { get; set; }
        public string notes { get; set; }
    }

    internal static class Program {
        internal static readonly string Root = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "AudioMeter");
        internal static readonly string Versions = Path.Combine(Root, "versions");
        internal static readonly string Stable = Path.Combine(Root, "AudioMeterSetup.exe");
        internal static readonly string Current = Path.Combine(Root, "current.txt");
        internal static readonly string Previous = Path.Combine(Root, "previous.txt");
        internal static readonly JavaScriptSerializer Json = new JavaScriptSerializer { MaxJsonLength = 262144 };
        internal const long MaxPackage = 512L * 1024 * 1024;
        private static Config config;
        internal static Config Settings {
            get {
                if (config == null) {
                    using (Stream s = Assembly.GetExecutingAssembly().GetManifestResourceStream("CloudConfig.json"))
                    using (var r = new StreamReader(s)) config = Json.Deserialize<Config>(r.ReadToEnd());
                    if (config == null || String.IsNullOrWhiteSpace(config.rsa_public_key_xml) ||
                        !Regex.IsMatch(config.release_repository ?? "", @"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$"))
                        throw new InvalidOperationException("Release service is not configured.");
                    RequireHttps(config.manifest_url);
                }
                return config;
            }
        }
        internal static Uri RequireHttps(string value) {
            Uri uri;
            if (!Uri.TryCreate(value, UriKind.Absolute, out uri) || uri.Scheme != "https" ||
                    !String.IsNullOrEmpty(uri.UserInfo))
                throw new InvalidDataException("HTTPS URL required.");
            return uri;
        }
        internal static Version ParseVersion(string value) {
            if (!Regex.IsMatch(value ?? "", @"^(0|[1-9][0-9]{0,3})\.(0|[1-9][0-9]{0,3})\.(0|[1-9][0-9]{0,3})$"))
                throw new InvalidDataException("Invalid release version.");
            return new Version(value);
        }
        internal static string ExeFor(string version) {
            ParseVersion(version);
            return Path.Combine(Versions, version, "AudioMeter.exe");
        }
        internal static string Installed() {
            if (!File.Exists(Current)) return null;
            string v = File.ReadAllText(Current).Trim();
            ParseVersion(v);
            return v;
        }
        internal static bool IsNew(Manifest m, string appVersion) {
            Version candidate = ParseVersion(m.version);
            string installed = Installed();
            if (installed != null && File.Exists(ExeFor(installed)) && candidate <= ParseVersion(installed)) return false;
            if (!String.IsNullOrEmpty(appVersion) && candidate <= ParseVersion(appVersion)) return false;
            return true;
        }
        internal static HttpResponseMessage Get(HttpClient client, Uri url, CancellationToken cancellation) {
            for (int i = 0; i < 8; i++) {
                using (var request = new HttpRequestMessage(HttpMethod.Get, url)) {
                    request.Headers.UserAgent.ParseAdd("AudioMeter-Setup/1.0");
                    request.Headers.CacheControl = new System.Net.Http.Headers.CacheControlHeaderValue { NoCache = true };
                    HttpResponseMessage response = client.SendAsync(request, HttpCompletionOption.ResponseHeadersRead, cancellation).GetAwaiter().GetResult();
                    int status = (int)response.StatusCode;
                    if (status >= 300 && status < 400 && response.Headers.Location != null) {
                        Uri redirect = new Uri(url, response.Headers.Location);
                        response.Dispose();
                        url = RequireHttps(redirect.AbsoluteUri);
                        continue;
                    }
                    if (!response.IsSuccessStatusCode) {
                        response.Dispose();
                        throw new IOException("Server returned HTTP " + status + ".");
                    }
                    return response;
                }
            }
            throw new IOException("Too many redirects.");
        }
        internal static HttpClient Client() {
            return new HttpClient(new HttpClientHandler { AllowAutoRedirect = false }) { Timeout = TimeSpan.FromSeconds(25) };
        }
        internal static long StreamCopy(Stream input, Stream output, long max, CancellationToken token, Action<long> progress) {
            byte[] buffer = new byte[65536]; long total = 0;
            while (true) {
                int read = input.ReadAsync(buffer, 0, buffer.Length, token).GetAwaiter().GetResult();
                if (read == 0) break;
                total += read;
                if (total > max) throw new InvalidDataException("File exceeds expected size.");
                output.Write(buffer, 0, read);
                if (progress != null) progress(total);
            }
            return total;
        }
        internal static Manifest Fetch() {
            using (var client = Client())
            using (var cts = new CancellationTokenSource(TimeSpan.FromSeconds(20)))
            using (var response = Get(client, RequireHttps(Settings.manifest_url), cts.Token))
            using (var data = new MemoryStream())
            using (var input = response.Content.ReadAsStreamAsync().GetAwaiter().GetResult()) {
                StreamCopy(input, data, 262144, cts.Token, null);
                var envelope = Json.Deserialize<Envelope>(Encoding.UTF8.GetString(data.ToArray()));
                byte[] payload = Convert.FromBase64String(envelope.payload);
                byte[] signature = Convert.FromBase64String(envelope.signature);
                using (var rsa = new RSACryptoServiceProvider(2048, new CspParameters(24))) {
                    rsa.PersistKeyInCsp = false;
                    rsa.FromXmlString(Settings.rsa_public_key_xml);
                    if (rsa.KeySize < 2048 || !rsa.VerifyData(payload, CryptoConfig.MapNameToOID("SHA256"), signature))
                        throw new CryptographicException("Release signature is invalid.");
                }
                var m = Json.Deserialize<Manifest>(Encoding.UTF8.GetString(payload));
                if (m == null || m.product != "AudioMeter" || m.size <= 0 || m.size > MaxPackage ||
                    !Regex.IsMatch(m.sha256 ?? "", "^[a-fA-F0-9]{64}$"))
                    throw new InvalidDataException("Invalid release manifest.");
                ParseVersion(m.version);
                Uri u = RequireHttps(m.url);
                string expected = "/" + Settings.release_repository + "/releases/download/v" + m.version + "/AudioMeter-" + m.version + "-win-x64.zip";
                if (u.Host != "github.com" || u.AbsolutePath != expected || !String.IsNullOrEmpty(u.Query) || !String.IsNullOrEmpty(u.Fragment))
                    throw new InvalidDataException("Release URL does not match the configured repository.");
                return m;
            }
        }
        internal static void Download(Manifest m, string output, Action<long> progress) {
            using (var client = Client())
            using (var cts = new CancellationTokenSource(TimeSpan.FromMinutes(20)))
            using (var response = Get(client, RequireHttps(m.url), cts.Token))
            using (var input = response.Content.ReadAsStreamAsync().GetAwaiter().GetResult())
            using (var file = new FileStream(output, FileMode.CreateNew, FileAccess.Write, FileShare.None)) {
                if (response.Content.Headers.ContentLength.HasValue && response.Content.Headers.ContentLength.Value != m.size)
                    throw new InvalidDataException("Unexpected download size.");
                if (StreamCopy(input, file, m.size, cts.Token, progress) != m.size)
                    throw new InvalidDataException("Incomplete download.");
            }
            using (var sha = SHA256.Create())
            using (var file = File.OpenRead(output)) {
                string hash = BitConverter.ToString(sha.ComputeHash(file)).Replace("-", "");
                if (!String.Equals(hash, m.sha256, StringComparison.OrdinalIgnoreCase))
                    throw new CryptographicException("Package checksum mismatch.");
            }
        }
        internal static void Extract(string archive, string stage) {
            Directory.CreateDirectory(stage);
            string prefix = Path.GetFullPath(stage) + Path.DirectorySeparatorChar;
            long total = 0;
            using (var zip = ZipFile.OpenRead(archive)) {
                if (zip.Entries.Count > 50000) throw new InvalidDataException("Too many files.");
                foreach (var e in zip.Entries) {
                    string name = e.FullName.Replace('\\', '/');
                    bool directory = name.EndsWith("/");
                    string[] parts = name.TrimEnd('/').Split('/');
                    foreach (string part in parts)
                        if (String.IsNullOrEmpty(part) || part == "." || part == ".." ||
                            part.IndexOfAny(Path.GetInvalidFileNameChars()) >= 0 ||
                            part.EndsWith(".") || part.EndsWith(" "))
                            throw new InvalidDataException("Unsafe archive path.");
                    string target = Path.GetFullPath(Path.Combine(stage, name.Replace('/', Path.DirectorySeparatorChar)));
                    if (!target.StartsWith(prefix, StringComparison.OrdinalIgnoreCase))
                        throw new InvalidDataException("Unsafe archive location.");
                    if (directory) { Directory.CreateDirectory(target); continue; }
                    total += e.Length;
                    if (total > 2L * 1024 * 1024 * 1024) throw new InvalidDataException("Unpacked package too large.");
                    Directory.CreateDirectory(Path.GetDirectoryName(target));
                    using (Stream input = e.Open())
                    using (var file = new FileStream(target, FileMode.CreateNew, FileAccess.Write, FileShare.None))
                        if (StreamCopy(input, file, e.Length, CancellationToken.None, null) != e.Length)
                            throw new InvalidDataException("Corrupt archive entry.");
                }
            }
            if (!File.Exists(Path.Combine(stage, "AudioMeter.exe")) || !Directory.Exists(Path.Combine(stage, "_internal")))
                throw new InvalidDataException("Missing application files.");
        }
        internal static void Activate(string version) {
            string temp = Current + "." + Guid.NewGuid().ToString("N") + ".tmp";
            File.WriteAllText(temp, version, new UTF8Encoding(false));
            try {
                if (File.Exists(Current)) File.Replace(temp, Current, Previous);
                else File.Move(temp, Current);
            } finally { if (File.Exists(temp)) File.Delete(temp); }
        }
        internal static void Shortcut() {
            string desktop = Environment.GetFolderPath(Environment.SpecialFolder.DesktopDirectory);
            if (String.IsNullOrEmpty(desktop)) return;
            var type = Type.GetTypeFromProgID("WScript.Shell");
            if (type == null) throw new InvalidOperationException("Windows shortcut service unavailable.");
            dynamic shell = Activator.CreateInstance(type);
            dynamic link = shell.CreateShortcut(Path.Combine(desktop, "AudioMeter.lnk"));
            link.TargetPath = Stable;
            link.Arguments = "--launch";
            link.WorkingDirectory = Root;
            link.Description = "AudioMeter Desktop";
            link.IconLocation = ExeFor(Installed()) + ",0";
            link.Save();
        }
        internal static string Install(Manifest m, Action<string,int> progress) {
            Directory.CreateDirectory(Versions);
            string work = Path.Combine(Root, ".staging-" + Guid.NewGuid().ToString("N"));
            Directory.CreateDirectory(work);
            string archive = Path.Combine(work, "package.zip");
            string stage = Path.Combine(work, "app");
            string target = Path.Combine(Versions, m.version);
            bool moved = false;
            try {
                progress("Downloading AudioMeter...", 0);
                int last = -1;
                Download(m, archive, n => {
                    int percent = (int)(n * 80 / m.size);
                    if (percent != last) { last = percent; progress("Downloading " + (n / 1048576.0).ToString("0.0") + " / " + (m.size / 1048576.0).ToString("0.0") + " MB", percent); }
                });
                progress("Verified package. Extracting...", 85);
                Extract(archive, stage);
                // Remove an orphan from a failed prior install only; never replace the active version.
                if (Directory.Exists(target)) {
                    if (Installed() == m.version && File.Exists(ExeFor(m.version)))
                        throw new IOException("Version already installed.");
                    Directory.Move(target, target + ".orphan-" + Guid.NewGuid().ToString("N"));
                }
                Directory.Move(stage, target);
                moved = true;
                if (!File.Exists(Stable)) {
                    string setupTemp = Path.Combine(work, "setup.exe");
                    File.Copy(Assembly.GetExecutingAssembly().Location, setupTemp);
                    File.Move(setupTemp, Stable);
                }
                Activate(m.version);  // last critical step; previous version remains untouched
                progress("Installation complete.", 100);
                try { Shortcut(); return ""; }
                catch (Exception e) { return "Installed, but desktop shortcut could not be created: " + e.Message; }
            } catch {
                if (moved && Installed() != m.version) {
                    try { Directory.Delete(target, true); } catch { }
                }
                throw;
            } finally { try { Directory.Delete(work, true); } catch { } }
        }
        internal static void Launch() {
            string v = Installed();
            if (v == null || !File.Exists(ExeFor(v))) throw new IOException("AudioMeter is not installed. Run the setup again.");
            Process.Start(new ProcessStartInfo(ExeFor(v)) { WorkingDirectory = Path.GetDirectoryName(ExeFor(v)), UseShellExecute = true });
        }
        internal static void VerifyLocalBuild() {
            // Runs on the Windows build runner, never touches user installation.
            string temp = Path.Combine(Path.GetTempPath(), "AudioMeter-test-" + Guid.NewGuid().ToString("N"));
            Directory.CreateDirectory(temp);
            try {
                if (ParseVersion("2.0.0") <= ParseVersion("1.9.9")) throw new Exception("Version test failed.");
                try { ParseVersion("../evil"); throw new Exception("Invalid version accepted"); } catch (InvalidDataException) { }
                string zip = Path.Combine(temp, "test.zip");
                using (var z = ZipFile.Open(zip, ZipArchiveMode.Create)) {
                    using (var w = new StreamWriter(z.CreateEntry("AudioMeter.exe").Open())) w.Write("test");
                    using (var w = new StreamWriter(z.CreateEntry("_internal/test.txt").Open())) w.Write("test");
                }
                Extract(zip, Path.Combine(temp, "safe"));
                if (!File.Exists(Path.Combine(temp, "safe", "_internal", "test.txt"))) throw new Exception("Extraction failed.");
                string bad = Path.Combine(temp, "bad.zip");
                using (var z = ZipFile.Open(bad, ZipArchiveMode.Create))
                    using (var w = new StreamWriter(z.CreateEntry("../escape.txt").Open())) w.Write("blocked");
                try { Extract(bad, Path.Combine(temp, "unsafe")); throw new Exception("Traversal accepted"); }
                catch (InvalidDataException) { }
                if (File.Exists(Path.Combine(temp, "escape.txt"))) throw new Exception("Path escaped.");
                using (var rsa = new RSACryptoServiceProvider(2048, new CspParameters(24))) {
                    rsa.PersistKeyInCsp = false;
                    byte[] data = Encoding.UTF8.GetBytes("test");
                    var signature = rsa.SignData(data, CryptoConfig.MapNameToOID("SHA256"));
                    if (!rsa.VerifyData(data, CryptoConfig.MapNameToOID("SHA256"), signature)) throw new Exception("RSA test failed.");
                    if (rsa.VerifyData(Encoding.UTF8.GetBytes("tampered"), CryptoConfig.MapNameToOID("SHA256"), signature)) throw new Exception("Tampered signature accepted.");
                }
            } finally { Directory.Delete(temp, true); }
        }
        [STAThread]
        static int Main(string[] args) {
            ServicePointManager.SecurityProtocol = SecurityProtocolType.Tls12;
            string mode = args.Length > 0 ? args[0] : "";
            string version = args.Length > 1 ? args[1] : null;
            try {
                if (mode == "--self-test") { VerifyLocalBuild(); Console.WriteLine("PASS"); return 0; }
                if (mode == "--check") {
                    Manifest m = Fetch();
                    if (!IsNew(m, version)) return 2;
                    Console.WriteLine(m.version); return 0;
                }
                if (mode == "--launch-after") {
                    int pid = Int32.Parse(version);
                    try { using (Process p = Process.GetProcessById(pid)) { if (!p.WaitForExit(20000)) return 3; } }
                    catch (ArgumentException) { }
                    Launch(); return 0;
                }
                if (mode == "--launch") { Launch(); return 0; }
                if (mode != "" && mode != "--update") throw new ArgumentException("Unknown setup option.");
                using (var mutex = new Mutex(false, @"Local\AudioMeterSetup")) {
                    bool locked;
                    try { locked = mutex.WaitOne(0); } catch (AbandonedMutexException) { locked = true; }
                    if (!locked) throw new InvalidOperationException("Another installation is running.");
                    try {
                        Application.EnableVisualStyles();
                        Application.SetCompatibleTextRenderingDefault(false);
                        using (var form = new SetupForm(mode == "--update", version)) {
                            Application.Run(form); return form.Result;
                        }
                    } finally { mutex.ReleaseMutex(); }
                }
            } catch (Exception e) {
                if (mode == "--check" || mode == "--self-test") Console.Error.WriteLine(e.Message);
                else MessageBox.Show(e.Message, "AudioMeter", MessageBoxButtons.OK, MessageBoxIcon.Error);
                return 3;
            }
        }
    }
    internal sealed class SetupForm : Form {
        private readonly bool updating; private readonly string appVersion;
        private readonly Label info; private readonly ProgressBar bar;
        private bool busy = true;
        internal int Result = 1;
        internal SetupForm(bool updating, string appVersion) {
            this.updating = updating; this.appVersion = appVersion;
            Text = updating ? "AudioMeter Update" : "AudioMeter Setup";
            Icon = System.Drawing.Icon.ExtractAssociatedIcon(Application.ExecutablePath);
            ClientSize = new Size(480, 240); StartPosition = FormStartPosition.CenterScreen;
            BackColor = Color.FromArgb(18, 22, 30); ForeColor = Color.White;
            FormBorderStyle = FormBorderStyle.FixedDialog; MaximizeBox = false;
            var title = new Label { Text = "AudioMeter", Font = new Font("Segoe UI", 25, FontStyle.Bold), Location = new Point(24, 24), AutoSize = true };
            info = new Label { Text = "Checking for the latest release...", Location = new Point(28, 90), Size = new Size(424, 70), Font = new Font("Segoe UI", 11) };
            bar = new ProgressBar { Location = new Point(28, 176), Size = new Size(424, 16), Style = ProgressBarStyle.Marquee };
            Controls.Add(title); Controls.Add(info); Controls.Add(bar);
            FormClosing += (s,e) => { if (busy) e.Cancel = true; };
            Shown += async (s,e) => await RunInstall();
        }
        private void Progress(string text, int value) {
            if (IsDisposed) return;
            BeginInvoke((Action)(() => { info.Text = text; bar.Style = ProgressBarStyle.Continuous; bar.Value = value; }));
        }
        private async Task RunInstall() {
            try {
                Manifest m = await Task.Run(() => Program.Fetch());
                if (!Program.IsNew(m, appVersion)) {
                    MessageBox.Show(this, "AudioMeter is already up to date.", "AudioMeter");
                    if (!updating) Program.Launch();
                    Result = 2; return;
                }
                string notes = String.IsNullOrWhiteSpace(m.notes) ? "" : "\n\n" + m.notes;
                if (notes.Length > 1300) notes = notes.Substring(0, 1300) + "...";
                if (MessageBox.Show(this, "Install AudioMeter " + m.version + " (" + (m.size / 1048576.0).ToString("0.0") + " MB)?" + notes,
                    Text, MessageBoxButtons.YesNo, MessageBoxIcon.Question) != DialogResult.Yes) return;
                string warning = await Task.Run(() => Program.Install(m, Progress));
                Result = 0;
                if (!String.IsNullOrEmpty(warning)) MessageBox.Show(this, warning, Text);
                if (!updating) Program.Launch();
            } catch (Exception e) {
                Result = 3; MessageBox.Show(this, e.Message, Text, MessageBoxButtons.OK, MessageBoxIcon.Error);
            } finally { busy = false; Close(); }
        }
    }
}
