// Per-user Windows helper: manual compose and opted-in reply tracking.
using System;
using System.Collections;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.IO.Compression;
using System.Linq;
using System.Net;
using System.Net.Mail;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using System.Security.Cryptography;
using System.Globalization;
using System.Web.Script.Serialization;
using System.Windows.Forms;
using System.Xml;
using Microsoft.Win32;

namespace PrismOutlook {
    public sealed class Part { public string text; public string href; }
    public sealed class Draft {
        public string to, subject, invitation_id, formatted;
        public Part[] parts;
        internal string validatedFormatting;
    }
    public sealed class Request { public int version; public long created; public Draft[] messages; }

    public static class DraftCodec {
        public const string Prefix = "prism-outlook://compose/?data=";
        public const int MaxBytes = 524288;
        public static bool Address(string value) {
            if (String.IsNullOrEmpty(value) || value.Length > 254 || Regex.IsMatch(value, @"[\s<>]")) return false;
            try { return new MailAddress(value).Address == value && Regex.IsMatch(value, @"^[^@,;]+@[^@,;]+\.[^@,;]+$"); }
            catch { return false; }
        }
        public static bool Link(string value) {
            Uri uri;
            if (String.IsNullOrEmpty(value) || value.Length > 8192 || Regex.IsMatch(value, @"[\x00-\x20\x7f]")) return false;
            if (value.StartsWith("mailto:", StringComparison.OrdinalIgnoreCase)) return Address(value.Substring(7));
            return Uri.TryCreate(value, UriKind.Absolute, out uri) &&
                (uri.Scheme == "https" || uri.Scheme == "http") && !String.IsNullOrEmpty(uri.Host) && String.IsNullOrEmpty(uri.UserInfo);
        }
        static readonly HashSet<string> RichTags = new HashSet<string> { "p", "br", "strong", "ul", "ol", "li", "a", "span" };
        static bool AllowedStyle(string tag, string value) {
            const string number = @"[0-9]{1,4}(?:\.[0-9]{1,5})?";
            if (tag == "p" || tag == "li")
                return Regex.IsMatch(value, @"\Amargin:0 0 " + number + "pt;line-height:" + number + @"%\z") ||
                    Regex.IsMatch(value, @"\Amargin:" + number + "pt 0 " + number + "pt " + number +
                        "pt;line-height:" + number + @"(?:%|pt);text-indent:-?" + number +
                        @"pt;text-align:(?:left|center|right|justify)\z");
            if (tag == "ol" || tag == "ul")
                return Regex.IsMatch(value, @"\Amargin:0;padding-left:" + number + @"pt\z");
            if (tag != "span") return false;
            return String.IsNullOrEmpty(value) || value.Split(';').All(declaration => Regex.IsMatch(declaration,
                @"\A(?:font-family:'[\p{L}\p{N}_. -]{1,64}'|font-size:" + number +
                @"pt|font-weight:bold|font-style:italic|text-decoration:(?:underline(?: line-through)?|line-through)|color:#[0-9a-fA-F]{6})\z"));
        }
        static string ValidateFormatting(string fragment) {
            var result = new StringBuilder();
            var settings = new XmlReaderSettings {
                ConformanceLevel = ConformanceLevel.Fragment, DtdProcessing = DtdProcessing.Prohibit,
                XmlResolver = null, MaxCharactersInDocument = MaxBytes
            };
            using (var reader = XmlReader.Create(new StringReader(fragment), settings)) {
                while (reader.Read()) {
                    if (reader.Depth > 12) throw new Exception("Message formatting is too deeply nested.");
                    if (reader.NodeType == XmlNodeType.Element) {
                        string tag = reader.Name;
                        if (!RichTags.Contains(tag) || reader.NamespaceURI.Length != 0)
                            throw new Exception("Unsupported message formatting.");
                        bool empty = reader.IsEmptyElement;
                        result.Append('<').Append(tag);
                        while (reader.MoveToNextAttribute()) {
                            string name = reader.Name, value = reader.Value;
                            if (tag == "a" && (name == "target" || name == "rel")) continue;
                            if ((tag == "p" || tag == "li") && (name == "data-prism-layout" || name == "data-prism-word")) continue;
                            if (tag == "span" && name == "data-prism-font") continue;
                            bool safe = (tag == "a" && name == "href" && Link(value)) ||
                                (name == "style" && AllowedStyle(tag, value)) ||
                                (tag == "ol" && name == "type" && (value == "a" || value == "1")) ||
                                (tag == "ol" && name == "start" && Regex.IsMatch(value, @"\A[1-9][0-9]{0,2}\z"));
                            if (!safe) throw new Exception("Unsupported message formatting attribute.");
                            result.Append(' ').Append(name).Append("=\"").Append(WebUtility.HtmlEncode(value)).Append('"');
                        }
                        reader.MoveToElement();
                        result.Append('>');
                        if (empty && tag != "br") result.Append("</").Append(tag).Append('>');
                    } else if (reader.NodeType == XmlNodeType.EndElement) {
                        result.Append("</").Append(reader.Name).Append('>');
                    } else if (reader.NodeType == XmlNodeType.Text || reader.NodeType == XmlNodeType.Whitespace) {
                        result.Append(WebUtility.HtmlEncode(reader.Value));
                    } else throw new Exception("Unsupported message formatting.");
                }
            }
            return result.ToString();
        }
        public static Request Decode(string input, DateTime utcNow) {
            if (input == null || input.Length > 24000 || !input.StartsWith(Prefix, StringComparison.Ordinal))
                throw new Exception("Invalid PRISM request. Return to PRISM and prepare the message again.");
            string encoded = input.Substring(Prefix.Length);
            if (!Regex.IsMatch(encoded, @"\A[A-Za-z0-9_-]+\z")) throw new Exception("Invalid PRISM request encoding.");
            encoded = encoded.Replace('-', '+').Replace('_', '/');
            encoded = encoded.PadRight((encoded.Length + 3) / 4 * 4, '=');
            byte[] compressed = Convert.FromBase64String(encoded);
            byte[] raw;
            using (var source = new MemoryStream(compressed))
            using (var gzip = new GZipStream(source, CompressionMode.Decompress))
            using (var output = new MemoryStream()) {
                var buffer = new byte[4096]; int count;
                while ((count = gzip.Read(buffer, 0, buffer.Length)) > 0) {
                    if (output.Length + count > MaxBytes) throw new Exception("Request too large. Use Download drafts in PRISM.");
                    output.Write(buffer, 0, count);
                }
                raw = output.ToArray();
            }
            var serializer = new JavaScriptSerializer { MaxJsonLength = MaxBytes, RecursionLimit = 12 };
            var request = serializer.Deserialize<Request>(new UTF8Encoding(false, true).GetString(raw));
            if (request == null || request.version != 2 || request.messages == null || request.messages.Length < 1 || request.messages.Length > 20)
                throw new Exception("Unsupported PRISM request. Download the latest helper from PRISM.");
            long now = (long)(utcNow - new DateTime(1970, 1, 1, 0, 0, 0, DateTimeKind.Utc)).TotalSeconds;
            if (request.created < now - 1800 || request.created > now + 120)
                throw new Exception("This request expired. Refresh the PRISM review page and try again.");
            foreach (Draft draft in request.messages) {
                if (draft == null || !Address(draft.to) || draft.subject == null || draft.subject.Length > 998
                    || Regex.IsMatch(draft.subject, @"[\x00-\x1f\x7f]") || draft.parts == null || draft.parts.Length > 4000)
                    throw new Exception("Invalid message fields. Check the recipient and sender in PRISM.");
                Guid invitation;
                if (!String.IsNullOrEmpty(draft.invitation_id) && !Guid.TryParse(draft.invitation_id, out invitation))
                    throw new Exception("Invalid invitation marker.");
                int characters = 0;
                foreach (Part part in draft.parts) {
                    if (part == null || part.text == null || (part.href != null && !Link(part.href)))
                        throw new Exception("Invalid message text or link.");
                    characters += part.text.Length;
                    if (characters > 100000) throw new Exception("Message too large. Use Download draft in PRISM.");
                }
                if (draft.formatted != null)
                    draft.validatedFormatting = ValidateFormatting(draft.formatted);
            }
            return request;
        }
        public static string Html(Draft draft) {
            var result = new StringBuilder("<!doctype html><html><head><meta charset=\"utf-8\"></head><body style=\"font-family:'Aptos Display',Arial,sans-serif;font-size:11pt\">");
            if (draft.validatedFormatting != null)
                return result.Append(draft.validatedFormatting).Append("</body></html>").ToString();
            foreach (Part part in draft.parts) {
                string text = WebUtility.HtmlEncode(part.text).Replace("\r\n", "\n").Replace("\r", "\n").Replace("\n", "<br>");
                if (part.href == null) result.Append(text);
                else result.Append("<a href=\"").Append(WebUtility.HtmlEncode(part.href)).Append("\">").Append(text).Append("</a>");
            }
            return result.Append("</body></html>").ToString();
        }
    }

    public static class ProtocolInstaller {
        public const string Filename = "PRISM_Outlook_Helper.exe";
        public const string ClassesRoot = @"Software\Classes";
        public static string Folder { get { return Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "PRISM", "OutlookHelper"); } }
        public static string Command(string exe) { return "\"" + exe + "\" \"%1\""; }

        static bool IsInstalledHelper(Process process, Process current, string target) {
            try {
                return process.Id != current.Id && process.SessionId == current.SessionId &&
                    String.Equals(process.MainModule.FileName, target, StringComparison.OrdinalIgnoreCase);
            } catch (InvalidOperationException) {
                return false;
            } catch (System.ComponentModel.Win32Exception) {
                return false;
            }
        }

        static void CloseRunningHelpers(string target) {
            using (var current = Process.GetCurrentProcess()) {
                var helpers = Process.GetProcessesByName(Path.GetFileNameWithoutExtension(target));
                try {
                    foreach (var helper in helpers) {
                        if (!IsInstalledHelper(helper, current, target)) continue;
                        try {
                            EventWaitHandle shutdown;
                            if (EventWaitHandle.TryOpenExisting(ReplyTracker.ShutdownEventName(helper.Id), out shutdown)) {
                                using (shutdown) shutdown.Set();
                                if (helper.WaitForExit(10000)) continue;
                            }
                            if (helper.CloseMainWindow() && helper.WaitForExit(2000)) continue;
                            if (!helper.HasExited) helper.Kill();
                        } catch (InvalidOperationException) {
                            if (!helper.HasExited) throw;
                        } catch (System.ComponentModel.Win32Exception) {
                            if (!helper.HasExited) throw;
                        }
                        if (!helper.WaitForExit(5000)) throw new IOException("The PRISM Outlook Helper is still running.");
                    }
                } finally {
                    foreach (var helper in helpers) helper.Dispose();
                }
            }
        }

        public static void Install(string source, string destination, string classesRoot) {
            string target = Path.GetFullPath(Path.Combine(destination, Filename));
            using (RegistryKey command = Registry.CurrentUser.OpenSubKey(classesRoot + @"\prism-outlook\shell\open\command")) {
                if (command != null && !String.Equals(command.GetValue("") as string, Command(target), StringComparison.OrdinalIgnoreCase))
                    throw new Exception("A different program owns the PRISM protocol. Its registration was left unchanged.");
            }
            Directory.CreateDirectory(destination);
            CloseRunningHelpers(target);
            if (!String.Equals(Path.GetFullPath(source), target, StringComparison.OrdinalIgnoreCase)) File.Copy(source, target, true);
            using (RegistryKey key = Registry.CurrentUser.CreateSubKey(classesRoot + @"\prism-outlook")) {
                key.SetValue("", "URL:PRISM Outlook Helper");
                key.SetValue("URL Protocol", "");
                using (RegistryKey icon = key.CreateSubKey("DefaultIcon")) icon.SetValue("", "\"" + target + "\",0");
                using (RegistryKey command = key.CreateSubKey(@"shell\open\command")) command.SetValue("", Command(target));
            }
        }
        public static void Uninstall(string destination, string classesRoot) {
            string keyPath = classesRoot + @"\prism-outlook";
            string expected = Command(Path.GetFullPath(Path.Combine(destination, Filename)));
            using (RegistryKey command = Registry.CurrentUser.OpenSubKey(keyPath + @"\shell\open\command")) {
                if (command == null) return;
                if (!String.Equals(command.GetValue("") as string, expected, StringComparison.OrdinalIgnoreCase))
                    throw new Exception("A different program owns the PRISM protocol. Its registration was left unchanged.");
            }
            Registry.CurrentUser.DeleteSubKeyTree(keyPath, false);
        }
    }

    public static class OutlookComposer {
        // An injected application also allows testing the compose-only contract without Outlook.
        public static void Open(dynamic application, Request request) {
            foreach (Draft draft in request.messages) {
                dynamic mail = null;
                try {
                    mail = application.CreateItem(0);
                    mail.To = draft.to;
                    mail.Subject = draft.subject;
                    mail.BodyFormat = 2;
                    mail.HTMLBody = DraftCodec.Html(draft);
                    if (!String.IsNullOrEmpty(draft.invitation_id)) {
                        dynamic property = null;
                        try { property = mail.UserProperties.Add("PRISMInvitationId", 1, false); property.Value = draft.invitation_id; }
                        catch { /* Some profiles strip custom properties; matching then requires unique source evidence. */ }
                        finally { Release(property); }
                    }
                    // Leave From and SendUsingAccount unset: Outlook selects its own account.
                    mail.Display(false);
                } finally { Release(mail); }
            }
        }
        static void Release(object value) { if (value != null && Marshal.IsComObject(value)) Marshal.ReleaseComObject(value); }
    }

    public enum ReplyScanScope { Configured, Inbox, Folder, Sent }

    public sealed class TrackingConnection {
        public int version; public long created; public string device_id, secret, work_path, relay_url;
        public string[] stores = new string[0]; public bool subfolders = true; public bool startup;
        public bool selected_folder_only;
        public string incoming_folder_id, incoming_folder_store, incoming_folder_path;
        internal bool HasSavedFolder() {
            return !String.IsNullOrEmpty(incoming_folder_id) && stores != null && stores.Contains(incoming_folder_store);
        }
        internal bool ScanFolderOnly(ReplyScanScope scope) {
            return scope == ReplyScanScope.Folder || scope == ReplyScanScope.Configured && selected_folder_only;
        }
    }

    public static class TrackingWire {
        public const string HelperVersion = "2.6.23";
        public const int MaxBytes = 2097152;
        public const string SyncPrefix = "prism-outlook://sync/?device=";
        public const string FolderSettingsPrefix = "prism-outlook://folders/?device=";
        public const string FolderActionPrefix = "prism-outlook://folder-action/?data=";
        public const string MessagePrefix = "prism-outlook://message/?data=";
        static readonly string[] Relays = new string[0]; // No production relay origins in this source distribution.
        public static bool Online(TrackingConnection connection) { return !String.IsNullOrEmpty(connection.relay_url); }
        public static string SyncDevice(string uri, out ReplyScanScope scope) {
            scope = ReplyScanScope.Configured;
            int baseLength = SyncPrefix.Length + 36;
            if (uri != null && uri.Length > baseLength) {
                string suffix = uri.Substring(baseLength);
                if (suffix == "&scope=inbox") scope = ReplyScanScope.Inbox;
                else if (suffix == "&scope=folder") scope = ReplyScanScope.Folder;
                else if (suffix == "&scope=sent") scope = ReplyScanScope.Sent;
                else throw new Exception("Invalid Outlook scan scope");
                uri = uri.Substring(0, baseLength);
            }
            return RequestDevice(uri,SyncPrefix);
        }
        public static string FolderSettingsDevice(string uri) { return RequestDevice(uri,FolderSettingsPrefix); }
        static string RequestDevice(string uri,string prefix) {
            Guid device;
            if (uri == null || uri.Length != prefix.Length + 36 ||
                !uri.StartsWith(prefix, StringComparison.Ordinal) ||
                !Guid.TryParseExact(uri.Substring(prefix.Length), "D", out device) || device == Guid.Empty)
                throw new Exception("Invalid reply tracking request");
            return device.ToString("D");
        }
        public static IDictionary<string, object> DecodeMessage(string uri, TrackingConnection connection, DateTime now) {
            if (connection == null || connection.stores == null || connection.stores.Length == 0 ||
                uri == null || uri.Length > 12000 || !uri.StartsWith(MessagePrefix, StringComparison.Ordinal))
                throw new Exception("Connect Outlook Classic before opening a message.");
            string encoded = uri.Substring(MessagePrefix.Length);
            if (!Regex.IsMatch(encoded, @"\A[A-Za-z0-9_-]+\z")) throw new Exception("Invalid Outlook message link.");
            string envelope = new UTF8Encoding(false, true).GetString(DecodeUrl(encoded));
            var request = Unpack(envelope, connection.secret);
            long created, seconds = (long)(now - new DateTime(1970, 1, 1, 0, 0, 0, DateTimeKind.Utc)).TotalSeconds;
            string mid = Text(request, "message_id"), entry = Text(request, "entry_id"), store = Text(request, "store_id");
            string preview = Text(request, "reply_request");
            if (Text(request, "version") != "1" || Text(request, "device_id") != connection.device_id ||
                !Int64.TryParse(Text(request, "created"), out created) || created < seconds - 600 || created > seconds + 30 ||
                (preview.Length > 0 && (!Online(connection) || !Regex.IsMatch(preview, @"\A[0-9a-f]{32}\z") || created < seconds - 300)) ||
                (mid.Length > 0 && !Regex.IsMatch(mid, @"\A<[^<>\s]{1,500}>\z")) ||
                (entry.Length > 0 && !Regex.IsMatch(entry, @"\A[0-9a-fA-F]{8,2048}\z")) ||
                (store.Length > 0 && !Regex.IsMatch(store, @"\A[0-9a-fA-F]{8,2048}\z")) ||
                (mid.Length == 0 && (entry.Length == 0 || store.Length == 0)))
                throw new Exception("Refresh PRISM to get a valid message link.");
            return request;
        }
        public static IDictionary<string, object> DecodeFolderAction(string uri, TrackingConnection connection, DateTime now) {
            if (connection == null || uri == null ||
                    uri.Length > 12000 || !uri.StartsWith(FolderActionPrefix, StringComparison.Ordinal))
                throw new Exception("Connect the Windows helper before choosing an Outlook folder.");
            string encoded = uri.Substring(FolderActionPrefix.Length);
            if (!Regex.IsMatch(encoded, @"\A[A-Za-z0-9_-]+\z")) throw new Exception("Invalid Outlook folder action.");
            var packet = Unpack(Encoding.UTF8.GetString(DecodeUrl(encoded)), connection.secret);
            long created, seconds = (long)(now - new DateTime(1970, 1, 1, 0, 0, 0, DateTimeKind.Utc)).TotalSeconds;
            string action = Text(packet, "action");
            string scope = Text(packet, "scope"), days = Text(packet, "days"), choice = Text(packet, "choice");
            bool check = action == "check" && Regex.IsMatch(Text(packet, "request"), @"\A[0-9a-f]{32}\z") &&
                (days == "30" || days == "90" || days == "180") &&
                ((scope == "inbox" || scope == "sent") && choice.Length == 0 ||
                 scope == "folder" && Regex.IsMatch(choice, @"\A[A-Za-z0-9_-]{1,4096}\z"));
            if (Text(packet, "version") != "1" || Text(packet, "device_id") != connection.device_id ||
                    !Int64.TryParse(Text(packet, "created"), out created) || created < seconds - 600 || created > seconds + 30 ||
                    !(action == "list" && Regex.IsMatch(Text(packet, "request"), @"\A[0-9a-f]{32}\z") ||
                      action == "scan" && Regex.IsMatch(choice, @"\A[A-Za-z0-9_-]{1,4096}\z") || check))
                throw new Exception("Refresh PRISM to get a valid folder action.");
            return packet;
        }
        internal static byte[] DecodeUrl(string value) {
            value = value.Replace('-', '+').Replace('_', '/');
            return Convert.FromBase64String(value.PadRight((value.Length + 3) / 4 * 4, '='));
        }
        public static JavaScriptSerializer Json() { return new JavaScriptSerializer { MaxJsonLength = MaxBytes * 2, RecursionLimit = 40 }; }
        public static string Text(IDictionary<string, object> row, string key) {
            object value; return row.TryGetValue(key, out value) && value != null ? Convert.ToString(value, CultureInfo.InvariantCulture) : "";
        }
        public static IEnumerable Rows(object value) { return value as IEnumerable ?? new object[0]; }
        public static string Sign(byte[] raw, string secret) {
            if (!Regex.IsMatch(secret ?? "", "^[0-9a-f]{64}$")) throw new Exception("Invalid local connection key");
            var key = new byte[32]; for (int i = 0; i < 32; i++) key[i] = Convert.ToByte(secret.Substring(i * 2, 2), 16);
            using (var mac = new HMACSHA256(key)) return BitConverter.ToString(mac.ComputeHash(raw)).Replace("-", "").ToLowerInvariant();
        }
        public static IDictionary<string, object> Unpack(string text, string secret) {
            var envelope = Json().Deserialize<Dictionary<string, object>>(text);
            byte[] raw = Convert.FromBase64String(Text(envelope, "payload"));
            string signature = Text(envelope, "signature"), actual = Sign(raw, secret);
            int difference = signature.Length ^ actual.Length;
            for (int i = 0; i < actual.Length; i++) difference |= actual[i] ^ (i < signature.Length ? signature[i] : 0);
            if (raw.Length > MaxBytes || difference != 0) throw new Exception("Invalid signed helper data");
            return Json().Deserialize<Dictionary<string, object>>(new UTF8Encoding(false, true).GetString(raw));
        }
        public static string Pack(object value, string secret) {
            byte[] raw = new UTF8Encoding(false).GetBytes(Json().Serialize(value));
            if (raw.Length > MaxBytes) throw new Exception("Helper batch too large");
            return Json().Serialize(new { payload = Convert.ToBase64String(raw), signature = Sign(raw, secret) });
        }
        public static void ValidatePath(string path) {
            string root = Path.GetFullPath(Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "PRISM", "OutlookTracking"));
            string full = Path.GetFullPath(path);
            if (!full.StartsWith(root + Path.DirectorySeparatorChar, StringComparison.OrdinalIgnoreCase) || Path.GetFileName(full) != "work.json")
                throw new Exception("Use a connection created by local PRISM");
            var directory = new DirectoryInfo(Path.GetDirectoryName(full));
            while (directory != null && directory.FullName.Length >= root.Length) {
                if (directory.Exists && (directory.Attributes & FileAttributes.ReparsePoint) != 0) throw new Exception("Redirected tracking folder rejected");
                directory = directory.Parent;
            }
        }
        public static TrackingConnection Decode(string uri) {
            const string prefix = "prism-outlook://track/?data=";
            if (uri == null || uri.Length > 12000 || !uri.StartsWith(prefix, StringComparison.Ordinal)) throw new Exception("Invalid tracking request");
            string data = uri.Substring(prefix.Length);
            if (!Regex.IsMatch(data, "^[A-Za-z0-9_-]+$")) throw new Exception("Invalid tracking request");
            data = data.Replace('-', '+').Replace('_', '/'); data = data.PadRight((data.Length + 3) / 4 * 4, '=');
            byte[] raw;
            using (var input = new MemoryStream(Convert.FromBase64String(data)))
            using (var unzip = new GZipStream(input, CompressionMode.Decompress))
            using (var output = new MemoryStream()) {
                byte[] buffer = new byte[1024]; int count;
                while ((count = unzip.Read(buffer, 0, buffer.Length)) > 0) {
                    if (output.Length + count > 65536) throw new Exception("Tracking request too large");
                    output.Write(buffer, 0, count);
                }
                raw = output.ToArray();
            }
            var connection = Json().Deserialize<TrackingConnection>(Encoding.UTF8.GetString(raw));
            Guid identifier;
            long now = (long)(DateTime.UtcNow - new DateTime(1970, 1, 1, 0, 0, 0, DateTimeKind.Utc)).TotalSeconds;
            if (connection == null || connection.version != 1 || !Guid.TryParse(connection.device_id, out identifier) ||
                connection.created < now - 1800 || connection.created > now + 120) throw new Exception("Tracking request expired; reconnect in PRISM");
            ReadWork(connection);
            // Mailbox and folder access is chosen in Outlook on this PC.
            return new TrackingConnection { version=connection.version, created=connection.created,
                device_id=connection.device_id, secret=connection.secret, work_path=connection.work_path, relay_url=connection.relay_url };
        }
        public static IDictionary<string, object> Exchange(TrackingConnection connection, string operation, object items,
                bool complete = true, bool limited = false, bool cancelled = false, bool ready = false, string folderRequest = null,
                string replyRequest = null, string scanRequest = null, string scanState = null, string scanStatus = null) {
            if (Array.IndexOf(Relays, connection.relay_url) < 0 || !String.IsNullOrEmpty(connection.work_path))
                throw new Exception("Unknown online PRISM destination");
            long timestamp = (long)(DateTime.UtcNow - new DateTime(1970, 1, 1, 0, 0, 0, DateTimeKind.Utc)).TotalSeconds;
            byte[] data = Encoding.UTF8.GetBytes(Pack(new {version=2, helper_version=HelperVersion, device_id=connection.device_id, operation=operation,
                timestamp=timestamp, nonce=Guid.NewGuid().ToString("N"), items=items, complete=complete, limited=limited,
                cancelled=cancelled, ready=ready, folder_request=folderRequest, reply_request=replyRequest,
                scan_request=scanRequest, scan_state=scanState, scan_status=scanStatus}, connection.secret));
            ServicePointManager.SecurityProtocol |= SecurityProtocolType.Tls12;
            var request = (HttpWebRequest)WebRequest.Create(connection.relay_url + "/v1/sync");
            request.Method = "POST";
            request.ContentType = "application/json";
            request.Headers["X-Prism-Device"] = connection.device_id;
            request.AllowAutoRedirect = false;
            // The online relay stops when idle and can take more than 15 seconds to start again.
            request.Timeout = 60000;
            request.ReadWriteTimeout = 60000;
            request.ContentLength = data.Length;
            using (var stream = request.GetRequestStream()) stream.Write(data, 0, data.Length);
            using (var answer = (HttpWebResponse)request.GetResponse())
            using (var stream = answer.GetResponseStream())
            using (var buffer = new MemoryStream()) {
                if (answer.StatusCode != HttpStatusCode.OK) throw new Exception("PRISM connection rejected");
                byte[] block = new byte[8192];
                int length;
                while ((length = stream.Read(block, 0, block.Length)) > 0) {
                    if (buffer.Length + length > MaxBytes * 2) throw new Exception("PRISM response too large");
                    buffer.Write(block, 0, length);
                }
                var response = Unpack(Encoding.UTF8.GetString(buffer.ToArray()), connection.secret);
                if (Text(response, "device_id") != connection.device_id) throw new Exception("Incorrect PRISM connection");
                return response;
            }
        }
        public static IDictionary<string, object> ReadWork(TrackingConnection connection) {
            IDictionary<string, object> work;
            if (Online(connection)) work = Exchange(connection, "work", null);
            else {
                ValidatePath(connection.work_path);
                if (new FileInfo(connection.work_path).Length > MaxBytes * 2) throw new Exception("Tracking data too large");
                work = Unpack(File.ReadAllText(connection.work_path, Encoding.UTF8), connection.secret);
            }
            long created = Convert.ToInt64(work["created"]);
            long now = (long)(DateTime.UtcNow - new DateTime(1970, 1, 1, 0, 0, 0, DateTimeKind.Utc)).TotalSeconds;
            if (Text(work, "device_id") != connection.device_id || created < now - 600 || created > now + 120)
                throw new Exception("Waiting for local PRISM. Start PRISM or reconnect in Settings.");
            object enabled; if (work.TryGetValue("enabled", out enabled) && enabled is bool && !(bool)enabled) throw new Exception("Disconnected in PRISM");
            return work;
        }
    }

    public sealed class ReplyDecisionClassifier {
        const int MaxBodyLength = 24000;
        readonly Dictionary<string, Regex> rules = new Dictionary<string, Regex>();
        internal readonly HashSet<string> Recheck = new HashSet<string>(StringComparer.Ordinal);

        private ReplyDecisionClassifier() {}

        public static ReplyDecisionClassifier FromWork(IDictionary<string, object> work) {
            object value, version;
            if (!work.TryGetValue("reply_decision_rules", out value)) return null;
            var definitions = value as IDictionary<string, object>;
            if (definitions == null || !definitions.TryGetValue("version", out version) || !Object.Equals(version, 1))
                return null;
            var classifier = new ReplyDecisionClassifier();
            try {
                foreach (string name in new[] { "quoted", "inline_quote", "reported", "accept", "decline",
                                               "conditional", "after", "scope", "courtesy" }) {
                    object raw;
                    if (!definitions.TryGetValue(name, out raw) || !(raw is string)) return null;
                    classifier.rules[name] = new Regex((string)raw, RegexOptions.IgnoreCase | RegexOptions.CultureInvariant,
                                                       TimeSpan.FromMilliseconds(100));
                }
            } catch (ArgumentException) { return null; }
            object keys;
            if (work.TryGetValue("reply_decision_keys", out keys) && keys is IEnumerable)
                foreach (object key in (IEnumerable)keys)
                    if (key is string) classifier.Recheck.Add((string)key);
            return classifier;
        }

        public string Classify(string body) {
            if (String.IsNullOrEmpty(body) || body.Length > MaxBodyLength) return "";
            try {
                var authored = new List<string>();
                foreach (string raw in Regex.Split(body, @"\r\n|\n|\r")) {
                    string line = raw.Trim();
                    if (line == "--" || rules["quoted"].IsMatch(line)) break;
                    authored.Add(line);
                }
                string text = Regex.Replace(String.Join(" ", authored), @"\s+", " ").Trim();
                string normal = rules["inline_quote"].Replace(text, quote => new string(' ', quote.Length))
                    .Replace('\u2019', '\'').Replace('\u2018', '\'').Replace('\u02bc', '\'');
                Match accept = rules["accept"].Match(normal), decline = rules["decline"].Match(normal);
                if (accept.Success == decline.Success) return "";

                Match decision = accept.Success ? accept : decline;
                int matchEnd = decision.Index + decision.Length;
                Match punctuation = Regex.Match(normal.Substring(matchEnd), @"[.!?]");
                int end = punctuation.Success ? matchEnd + punctuation.Index + 1 : normal.Length;
                int start = decision.Index == 0 ? 0 :
                    normal.LastIndexOfAny(new[] { '.', '!', '?' }, decision.Index - 1) + 1;
                string remaining = String.Join(" ", Regex.Split(normal.Substring(end), @"[.!?]+")
                    .Select(sentence => sentence.Trim()).Where(sentence => !rules["courtesy"].IsMatch(sentence)));
                string suffix = normal.Substring(matchEnd, end - matchEnd) + " " + remaining;
                if ((punctuation.Success && punctuation.Value == "?")
                    || rules["reported"].IsMatch(normal.Substring(start, decision.Index - start))
                    || rules["conditional"].IsMatch(normal.Substring(0, end) + " " + remaining)
                    || rules["scope"].IsMatch(normal.Substring(start, end - start))
                    || (accept.Success && rules["after"].IsMatch(suffix))
                    || (decline.Success && Regex.IsMatch(suffix, @"\b(?:but|however|instead)\b", RegexOptions.IgnoreCase)))
                    return "";
                return accept.Success ? "Accepted" : "Declined";
            } catch (RegexMatchTimeoutException) { return ""; }
        }
    }

    public static class OutlookReplyScanner {
        public static void Release(object value) { if (value != null && Marshal.IsComObject(value)) Marshal.ReleaseComObject(value); }
        public static List<KeyValuePair<string,string>> ReadMailboxes(dynamic stores, out int unavailable) {
            var mailboxes = new List<KeyValuePair<string,string>>();
            unavailable = 0;
            int count = (int)stores.Count;
            for (int i = 1; i <= count; i++) {
                dynamic store = null;
                try {
                    store = stores.Item(i);
                    string id = (string)store.StoreID, name = (string)store.DisplayName;
                    if (String.IsNullOrEmpty(id) || String.IsNullOrEmpty(name)) {
                        unavailable++;
                        continue;
                    }
                    mailboxes.Add(new KeyValuePair<string,string>(id, name));
                } catch (COMException) {
                    // A disconnected or unavailable store must not prevent selection of other mailboxes.
                    unavailable++;
                } finally { Release(store); }
            }
            return mailboxes;
        }
        public static string Prop(dynamic item, string tag) {
            try { return Convert.ToString(item.PropertyAccessor.GetProperty("http://schemas.microsoft.com/mapi/proptag/" + tag)) ?? ""; }
            catch { return ""; }
        }
        public static string Header(dynamic item, string property) {
            string value = Prop(item, property + "001F"); return value.Length > 0 ? value : Prop(item, property + "001E");
        }
        public static string Smtp(dynamic address) {
            dynamic user = null;
            try {
                if (String.Equals((string)address.Type, "EX", StringComparison.OrdinalIgnoreCase)) {
                    string smtp = Header(address, "0x39FE");
                    if (DraftCodec.Address(smtp)) return smtp.Trim().ToLowerInvariant();
                    user = address.GetExchangeUser(); if (user != null) return ((string)user.PrimarySmtpAddress ?? "").ToLowerInvariant();
                }
                string email = (string)address.Address;
                return DraftCodec.Address(email) ? email.ToLowerInvariant() : "";
            } catch { return ""; } finally { Release(user); }
        }
        public static string Sender(dynamic mail) {
            dynamic address = null;
            try {
                string smtp = Header(mail, "0x5D01");
                if (DraftCodec.Address(smtp)) return smtp.Trim().ToLowerInvariant();
                address = mail.Sender; string email = address != null ? Smtp(address) : "";
                if (!String.IsNullOrEmpty(email)) return email;
                email = (string)mail.SenderEmailAddress;
                return DraftCodec.Address(email) ? email.ToLowerInvariant() : "";
            } catch { return ""; } finally { Release(address); }
        }
        public static string NormalSubject(string value) {
            return Regex.Replace((value ?? "").Trim(), @"^(?:(?:re|fw|fwd|aw)\s*:\s*)+", "", RegexOptions.IgnoreCase).ToLowerInvariant();
        }
        public static List<string> MessageIds(string value) {
            var result = new List<string>();
            foreach (Match match in Regex.Matches(value ?? "", @"<[^<>\s]{1,500}>")) {
                if (!result.Contains(match.Value)) result.Add(match.Value);
                if(result.Count>=20)break;
            }
            return result;
        }
        public static string Hash(string value) {
            using(var sha=SHA256.Create())return BitConverter.ToString(sha.ComputeHash(Encoding.UTF8.GetBytes(value ?? ""))).Replace("-","").ToLowerInvariant();
        }
        public static void AddMessageText(dynamic mail, Dictionary<string,object> record, bool shared=false) {
            const int limit = 24000;
            try {
                string body = (string)mail.Body ?? "";
                int length = Math.Min(body.Length, limit);
                if (length > 0 && Char.IsHighSurrogate(body[length-1])) length--;
                record[shared ? "shared_message_text" : "message_text"] = body.Substring(0,length);
                record["text_truncated"] = length < body.Length;
            } catch (COMException) {} catch (Microsoft.CSharp.RuntimeBinder.RuntimeBinderException) {}
        }
        static void AddMessageLocation(dynamic mail, Dictionary<string,object> record) {
            dynamic folder = null;
            try {
                folder = mail.Parent;
                record["entry_id"] = (string)mail.EntryID;
                record["store_id"] = (string)folder.StoreID;
            } catch (COMException) {} catch (Microsoft.CSharp.RuntimeBinder.RuntimeBinderException) {}
            finally { Release((object)folder); }
        }
        public static Dictionary<string, object> ReadReply(dynamic mail, string mailbox) {
            string sender = Sender(mail), subject = (string)mail.Subject ?? "", messageClass = (string)mail.MessageClass ?? "";
            string headers = Header(mail, "0x007D");
            var parents = MessageIds(Header(mail, "0x1042"));
            var refs = MessageIds(Header(mail, "0x1039"));
            if (parents.Count > 1) foreach (string parent in parents) if (!refs.Contains(parent)) refs.Add(parent);
            string entryId = (string)mail.EntryID, storeId = "";
            dynamic folder = null;
            try { folder = mail.Parent; storeId = (string)folder.StoreID; }
            catch {} finally { Release(folder); }
            return new Dictionary<string, object> {
                {"kind","reply"}, {"message_id",Header(mail,"0x1035").Trim()},
                {"entry_key",Hash(entryId)}, {"entry_id",entryId}, {"store_id",storeId}, {"sender",sender}, {"subject",subject.Length > 998 ? subject.Substring(0,998) : subject},
                {"received_at",((DateTime)mail.ReceivedTime).ToUniversalTime().ToString("o")},
                {"in_reply_to",parents.Count == 1 ? parents[0] : ""}, {"references",refs}, {"mailbox",mailbox},
                {"automatic",messageClass.IndexOf("OofTemplate",StringComparison.OrdinalIgnoreCase)>=0 || Regex.IsMatch(headers,@"^Auto-Submitted:\s*(?:auto-replied|auto-generated)\b",RegexOptions.IgnoreCase|RegexOptions.Multiline)},
                {"delivery_failure",messageClass.StartsWith("REPORT.",StringComparison.OrdinalIgnoreCase) && messageClass.EndsWith(".NDR",StringComparison.OrdinalIgnoreCase)} };
        }
        public static Dictionary<string, object> ReadSent(dynamic mail) {
            var recipients = new List<string>(); dynamic collection = null;
            try {
                collection = mail.Recipients;
                for (int i=1;i<=(int)collection.Count;i++) {
                    dynamic recipient=null, address=null;
                    try {
                        recipient=collection.Item(i); address=recipient.AddressEntry;
                        string email=Smtp(address);
                        if (email.Length==0) email=Header(recipient,"0x39FE").Trim().ToLowerInvariant();
                        if(DraftCodec.Address(email)) recipients.Add(email);
                    }
                    finally { Release(address);Release(recipient); }
                }
            } finally { Release(collection); }
            string marker="";dynamic property=null;
            try { property=mail.UserProperties.Find("PRISMInvitationId");if(property!=null)marker=Convert.ToString(property.Value); }
            catch {} finally { Release(property); }
            return new Dictionary<string, object> { {"kind","sent"},{"message_id",Header(mail,"0x1035").Trim()},
                {"invitation_id",marker},{"recipients",recipients},{"subject",(string)mail.Subject ?? ""},
                {"sent_at",((DateTime)mail.SentOn).ToUniversalTime().ToString("o")} };
        }
        public static void OpenMessage(dynamic application, TrackingConnection connection, IDictionary<string, object> request) {
            string mid = TrackingWire.Text(request, "message_id"), entry = TrackingWire.Text(request, "entry_id");
            string storeId = TrackingWire.Text(request, "store_id");
            dynamic session = null, item = null, stores = null;
            try {
                session = application.Session;
                if (entry.Length > 0 && Array.IndexOf(connection.stores, storeId) >= 0) {
                    try { item = session.GetItemFromID(entry, storeId); } catch (COMException) {}
                    if (item != null && (mid.Length == 0 || Header(item, "0x1035").Trim() == mid)) {
                        UseMessage(item, connection, request);
                        return;
                    }
                    Release(item); item = null;
                }
                if (mid.Length > 0) {
                    stores = session.Stores;
                    int remaining = 250, matches = 0;
                    string filter = "@SQL=" + ((char)34) + "http://schemas.microsoft.com/mapi/proptag/0x1035001F" +
                        ((char)34) + " = '" + mid.Replace("'", "''") + "'";
                    object found = null;
                    try {
                        for (int i = 1; i <= (int)stores.Count && remaining > 0 && matches < 2; i++) {
                            dynamic store = null, root = null;
                            try {
                                store = stores.Item(i);
                                if (Array.IndexOf(connection.stores, (string)store.StoreID) < 0) continue;
                                root = store.GetRootFolder();
                                FindMessage(root, filter, mid, ref remaining, ref matches, ref found);
                            } catch (COMException) {} finally { Release(root); Release(store); }
                        }
                        if (matches == 1 && remaining > 0) {
                            UseMessage((dynamic)found, connection, request);
                            return;
                        }
                    } finally { Release(found); }
                }
                throw new Exception("Outlook could not find one matching email in the selected mailboxes.");
            } finally { Release(stores); Release(item); Release(session); }
        }
        static void UseMessage(dynamic item, TrackingConnection connection, IDictionary<string, object> request) {
            string preview = TrackingWire.Text(request, "reply_request");
            if (preview.Length == 0) {
                item.Display(false);
                return;
            }
            if ((int)item.Class != 43) throw new Exception("Outlook could not read this email.");
            string body = (string)item.Body ?? "";
            var authored = new StringBuilder();
            foreach (string raw in body.Replace("\r\n", "\n").Replace('\r', '\n').Split('\n')) {
                string line = raw.Trim();
                if (Regex.IsMatch(line, @"^(?:>|--$|From\s*:|Sent\s*:|On .{1,500} wrote\s*:|[-_]{2,}(?:\s*(?:original|forwarded) message.*|[-_]*$))", RegexOptions.IgnoreCase))
                    break;
                int left = 24000 - authored.Length;
                if (line.Length + Environment.NewLine.Length > left) {
                    left = Math.Min(line.Length, left);
                    if (left > 0 && Char.IsHighSurrogate(line[left - 1])) left--;
                    authored.Append(line, 0, left);
                    break;
                }
                authored.AppendLine(line);
            }
            TrackingWire.Exchange(connection, "reply_text", authored.ToString().Trim(), replyRequest:preview);
        }
        static void FindMessage(dynamic folder, string filter, string mid, ref int remaining, ref int matches, ref object found) {
            if (remaining-- <= 0) return;
            dynamic items = null, matching = null, children = null;
            try {
                try {
                    items = folder.Items;
                    matching = items.Restrict(filter);
                    for (int i = 1; i <= (int)matching.Count && matches < 2; i++) {
                        dynamic item = null;
                        try {
                            item = matching.Item(i);
                            if (Header(item, "0x1035").Trim() != mid) continue;
                            if (++matches == 1) { found = (object)item; item = null; }
                        } finally { Release(item); }
                    }
                } catch (COMException) {}
                if (matches >= 2 || remaining <= 0) return;
                children = folder.Folders;
                for (int i = 1; i <= (int)children.Count && remaining > 0 && matches < 2; i++) {
                    dynamic child = null;
                    try {
                        child = children.Item(i);
                        FindMessage(child, filter, mid, ref remaining, ref matches, ref found);
                    } catch (COMException) {} finally { Release(child); }
                }
            } finally { Release(children); Release(matching); Release(items); }
        }
        sealed class ProjectSends {
            readonly HashSet<string> accountEmails = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
            readonly HashSet<string> creators = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
            readonly Dictionary<string, IDictionary<string,object>> invitations = new Dictionary<string, IDictionary<string,object>>();
            public ProjectSends(dynamic session, object invitationRows) {
                foreach (IDictionary<string,object> row in TrackingWire.Rows(invitationRows)) {
                    string creator = TrackingWire.Text(row, "created_by");
                    if (DraftCodec.Address(creator)) creators.Add(creator);
                    string id = TrackingWire.Text(row, "id");
                    if (id.Length > 0) invitations[id] = row;
                }
                dynamic accounts = null;
                try {
                    accounts = session.Accounts;
                    for (int index=1; index<=(int)accounts.Count; index++) {
                        dynamic account = null;
                        try {
                            account = accounts.Item(index);
                            string email = (string)account.SmtpAddress;
                            if (DraftCodec.Address(email)) accountEmails.Add(email.Trim());
                        } catch (COMException) {} finally { OutlookReplyScanner.Release((object)account); }
                    }
                } catch {} finally { OutlookReplyScanner.Release((object)accounts); }
            }

            public Dictionary<string,object> Match(dynamic mail, string mid) {
                if (mid.Length == 0 || !(bool)mail.Sent || !((string)mail.MessageClass).StartsWith("IPM.Note", StringComparison.OrdinalIgnoreCase))
                    return null;
                string sender = OutlookReplyScanner.Sender(mail);
                bool account = accountEmails.Contains(sender);
                if (!account && !creators.Contains(sender)) return null;
                Dictionary<string,object> record = OutlookReplyScanner.ReadSent(mail);
                string marker = TrackingWire.Text(record, "invitation_id"),
                    subject = TrackingWire.Text(record, "subject").Trim();
                if (subject.Length == 0 ||
                    !String.Equals(subject, NormalSubject(subject), StringComparison.OrdinalIgnoreCase)) return null;
                bool knownMarker = invitations.ContainsKey(marker);
                var recipients = new HashSet<string>((List<string>)record["recipients"], StringComparer.OrdinalIgnoreCase);
                if (!invitations.Values.Any(row =>
                    recipients.Contains(TrackingWire.Text(row,"recipient_email")) &&
                    (knownMarker ? TrackingWire.Text(row,"id") == marker :
                        String.Equals(TrackingWire.Text(row,"subject").Trim(),subject,StringComparison.OrdinalIgnoreCase)) &&
                    (String.Equals(TrackingWire.Text(row,"created_by"),sender,StringComparison.OrdinalIgnoreCase) ||
                        account && TrackingWire.Text(row,"created_by") == "local")))
                    return null;
                record["source"] = "project_folder";
                record["sender"] = sender;
                record["sender_is_account"] = account;
                return record;
            }

            public void AddReplyEvidence(dynamic mail, Dictionary<string,object> reply) {
                string sender = TrackingWire.Text(reply,"sender");
                bool account = accountEmails.Contains(sender);
                if ((!account && !creators.Contains(sender)) || !(bool)mail.Sent) return;
                var sent = OutlookReplyScanner.ReadSent(mail);
                reply["project_recipients"] = sent["recipients"];
                reply["project_sent_at"] = sent["sent_at"];
                reply["project_utc_offset_minutes"] = (int)TimeZoneInfo.Local.GetUtcOffset((DateTime)mail.SentOn).TotalMinutes;
                reply["sender_is_account"] = account;
            }
        }

        public static List<Dictionary<string,object>> Scan(dynamic application, TrackingConnection connection,
                IDictionary<string,object> work, out bool limited, ReplyScanScope scope=ReplyScanScope.Configured, int days=30) {
            DateTime cutoff=DateTime.UtcNow.AddDays(-days);
            var result = new List<Dictionary<string,object>>(); limited=false;
            var targets = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
            var priorRecipients = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
            var pairs = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
            var known = new HashSet<string>(StringComparer.Ordinal);
            var sentKnown = new HashSet<string>(StringComparer.Ordinal);
            var seen = new HashSet<string>(StringComparer.Ordinal);
            var projectReviews = new HashSet<string>(StringComparer.Ordinal);
            var textKeys = new HashSet<string>(StringComparer.Ordinal);
            var folderDecisions = new HashSet<string>(StringComparer.Ordinal);
            var observedFolderDecisions = new HashSet<string>(StringComparer.Ordinal);
            bool shareText = TrackingWire.Online(connection) && work.ContainsKey("share_message_text") &&
                Object.Equals(work["share_message_text"],true);
            bool includeText = shareText || (!TrackingWire.Online(connection) && work.ContainsKey("include_message_text") &&
                Object.Equals(work["include_message_text"],true));
            var classifier = TrackingWire.Online(connection) ? ReplyDecisionClassifier.FromWork(work) : null;
            if (includeText && work.ContainsKey("message_text_keys"))
                foreach (object key in (System.Collections.IEnumerable)work["message_text_keys"]) textKeys.Add(Convert.ToString(key));
            if(work.ContainsKey("seen_replies"))foreach(object key in (System.Collections.IEnumerable)work["seen_replies"])seen.Add(Convert.ToString(key));
            if(work.ContainsKey("reply_folder_decisions"))
                foreach(object key in (System.Collections.IEnumerable)work["reply_folder_decisions"])folderDecisions.Add(Convert.ToString(key));
            if(work.ContainsKey("project_review_keys"))foreach(object key in (System.Collections.IEnumerable)work["project_review_keys"])projectReviews.Add(Convert.ToString(key));
            foreach (IDictionary<string,object> row in TrackingWire.Rows(work["invitations"])) {
                string email=TrackingWire.Text(row,"recipient_email"); targets.Add(email);
                if (TrackingWire.Text(row,"sent_at").Length > 0) priorRecipients.Add(email);
                pairs.Add(email+"|"+NormalSubject(TrackingWire.Text(row,"subject")));
            }
            foreach (IDictionary<string,object> row in TrackingWire.Rows(work["sent_links"])) {
                string mid=TrackingWire.Text(row,"message_id");known.Add(mid);
                bool needsText = includeText && row.ContainsKey("needs_text") && Object.Equals(row["needs_text"],true);
                if (!needsText && (!row.ContainsKey("confirmed") || Object.Equals(row["confirmed"], true))) sentKnown.Add(mid);
            }
            if (work.ContainsKey("thread_ids"))
                foreach (object value in (System.Collections.IEnumerable)work["thread_ids"]) known.Add(Convert.ToString(value));
            dynamic stores=null, session=null;
            var pendingStores = new HashSet<string>(connection.stores, StringComparer.Ordinal);
            bool selectedFolderScanned = false;
            bool folderOnly = connection.ScanFolderOnly(scope);
            try {
                session=application.Session;
                stores=session.Stores;
                var projectSends = new ProjectSends(session, work["invitations"]);
                for(int i=1;i<=(int)stores.Count;i++) {
                    dynamic store=null,incoming=null,sent=null;
                    bool selected = false;
                    try {
                        store=stores.Item(i);string storeId=(string)store.StoreID;
                        if(!pendingStores.Remove(storeId))continue;
                        selected = true;
                        string mailbox=(string)store.DisplayName;
                        try {
                            sent=store.GetDefaultFolder(5);
                            ScanFolder(sent,true,mailbox,targets,pairs,known,sentKnown,seen,result,ref limited,
                                includeText:includeText,textKeys:textKeys,cutoff:cutoff,shareText:shareText);
                        } catch { limited=true; }
                        try {
                            int folders=0;
                            if (scope != ReplyScanScope.Sent && !folderOnly) {
                                incoming=store.GetDefaultFolder(6);
                                ScanInbox(incoming,scope==ReplyScanScope.Inbox || connection.subfolders,mailbox,targets,pairs,known,sentKnown,seen,result,
                                    ref folders,ref limited,projectSends,projectReviews,false,includeText,textKeys,folderDecisions,observedFolderDecisions,true,classifier,cutoff,priorRecipients,shareText);
                            } else if (folderOnly && String.Equals(storeId,connection.incoming_folder_store,StringComparison.Ordinal)
                                    && !String.IsNullOrEmpty(connection.incoming_folder_id)) {
                                incoming=session.GetFolderFromID(connection.incoming_folder_id,storeId);
                                if (incoming != null && String.Equals((string)incoming.StoreID,storeId,StringComparison.Ordinal)
                                        && (int)incoming.DefaultItemType == 0) {
                                    ScanInbox(incoming,true,mailbox,targets,pairs,known,sentKnown,seen,result,
                                        ref folders,ref limited,projectSends,projectReviews,true,includeText,textKeys,folderDecisions,observedFolderDecisions,classifier:classifier,cutoff:cutoff,priorRecipients:priorRecipients,shareText:shareText);
                                    selectedFolderScanned=true;
                                }
                            }
                        } catch { limited=true; }
                        if (sent != null)
                            ScanFolder(sent,true,mailbox,targets,pairs,known,sentKnown,seen,result,ref limited,
                                projectSends,projectReviews,includeText:includeText,textKeys:textKeys,sentFollowups:true,cutoff:cutoff,shareText:shareText);
                    } catch { if (selected) limited=true; }
                    finally { Release(incoming);Release(sent);Release(store); }
                }
            } finally { Release(stores); Release(session); }
            if (pendingStores.Count > 0 || folderOnly && !selectedFolderScanned) limited = true;
            // Copies in conflicting folders provide no folder decision within this scan.
            foreach (var reply in result.Where(item=>item.ContainsKey("folder_outcome"))) {
                string mid=TrackingWire.Text(reply,"message_id");
                string key=Hash(mid.Length>0 ? mid : TrackingWire.Text(reply,"entry_key"));
                string other=TrackingWire.Text(reply,"folder_outcome")=="Accepted" ? "Declined" : "Accepted";
                if(observedFolderDecisions.Contains(key+"|"+other)) reply.Remove("folder_outcome");
            }
            return result;
        }
        static void ScanInbox(dynamic folder,bool recurse,string mailbox,HashSet<string> targets,HashSet<string> pairs,HashSet<string> known,HashSet<string> sentKnown,HashSet<string> seen,List<Dictionary<string,object>> result,ref int folders,ref bool limited,
            ProjectSends projectSends, HashSet<string> projectReviews, bool project, bool includeText,
            HashSet<string> textKeys, HashSet<string> folderDecisions, HashSet<string> observedFolderDecisions, bool inboxRoot=false,
            ReplyDecisionClassifier classifier=null, DateTime? cutoff=null, HashSet<string> priorRecipients=null, bool shareText=false) {
            if(++folders>50){limited=true;return;}
            string name=(string)folder.Name;
            bool accepted=name.IndexOf("accepted",StringComparison.OrdinalIgnoreCase)>=0;
            bool declined=name.IndexOf("declined",StringComparison.OrdinalIgnoreCase)>=0;
            string folderOutcome=accepted==declined ? "" : accepted ? "Accepted" : "Declined";
            if(project)
                ScanFolder(folder,false,mailbox,targets,pairs,known,sentKnown,seen,result,ref limited,projectSends,projectReviews,
                    projectOriginals:true,includeText:includeText,textKeys:textKeys,cutoff:cutoff,shareText:shareText);
            ScanFolder(folder,false,mailbox,targets,pairs,known,sentKnown,seen,result,ref limited,
                project ? projectSends : null,projectReviews,includeText:includeText,textKeys:textKeys,classifier:classifier,cutoff:cutoff,priorRecipients:priorRecipients,shareText:shareText,
                folderOutcome:folderOutcome,folderDecisions:folderDecisions,observedFolderDecisions:observedFolderDecisions);
            if(!recurse && !inboxRoot)return;
            dynamic children=null;
            try {
                children=folder.Folders;
                for(int i=1;i<=(int)children.Count;i++) {
                    dynamic child=null;
                    try {
                        child=children.Item(i);
                        bool projectFolder = project || String.Equals((string)child.Name,"LKYGBPC",StringComparison.OrdinalIgnoreCase);
                        if (recurse || projectFolder)
                            ScanInbox(child,recurse || projectFolder,mailbox,targets,pairs,known,sentKnown,seen,result,ref folders,ref limited,
                                projectSends,projectReviews,projectFolder,includeText,textKeys,folderDecisions,observedFolderDecisions,classifier:classifier,cutoff:cutoff,priorRecipients:priorRecipients,shareText:shareText);
                    }
                    finally{Release(child);} if(folders>=50 && i<(int)children.Count){limited=true;break;}
                }
            } finally { Release(children); }
        }
        static void ScanFolder(dynamic folder,bool sent,string mailbox,HashSet<string> targets,HashSet<string> pairs,HashSet<string> known,HashSet<string> sentKnown,HashSet<string> seen,List<Dictionary<string,object>> result,ref bool limited,
            ProjectSends projectSends=null, HashSet<string> projectReviews=null, bool projectOriginals=false,
            bool includeText=false, HashSet<string> textKeys=null, bool sentFollowups=false,
            ReplyDecisionClassifier classifier=null, DateTime? cutoff=null, HashSet<string> priorRecipients=null, bool shareText=false,
            string folderOutcome="", HashSet<string> folderDecisions=null, HashSet<string> observedFolderDecisions=null) {
            DateTime since=cutoff ?? DateTime.UtcNow.AddDays(-30);
            dynamic items=null;
            try {
                items=folder.Items;items.Sort(sent?"[SentOn]":"[ReceivedTime]",true);
                int count=(int)items.Count, cap=since<DateTime.UtcNow.AddDays(-31) ? (sent?4500:7500) : (sent?1500:2500);
                int size=Math.Min(count,cap);
                bool chronological=projectSends != null && !projectOriginals;
                for(int offset=1;offset<=size;offset++) {
                    int i=chronological ? size+1-offset : offset;
                    dynamic mail=null;
                    try {
                        mail=items.Item(i);
                        DateTime at=((DateTime)(sent?mail.SentOn:mail.ReceivedTime)).ToUniversalTime();
                        if(at<since) {
                            if(chronological)continue;
                            break;
                        }
                        if(i==cap && count>cap)limited=true;
                        if(result.Count>=600){limited=true;break;}
                        string mid=Header(mail,"0x1035").Trim();
                        if(sent && !sentFollowups) {
                            if(sentKnown.Contains(mid))continue;
                            var record=ReadSent(mail);bool related=false;
                            if (includeText && TrackingWire.Text(record,"invitation_id").Length==0 &&
                                !String.Equals(TrackingWire.Text(record,"subject").Trim(),NormalSubject(TrackingWire.Text(record,"subject")),
                                    StringComparison.OrdinalIgnoreCase)) continue;
                            foreach(string email in (List<string>)record["recipients"])
                                if(targets.Contains(email) && (TrackingWire.Text(record,"invitation_id").Length>0 || pairs.Contains(email+"|"+NormalSubject(TrackingWire.Text(record,"subject")))))related=true;
                            if(!related || mid.Length==0)continue;
                            record["sender"] = Sender(mail);
                            AddMessageLocation(mail, record);
                            if(includeText) AddMessageText(mail,record,shareText);
                            result.Add(record);known.Add(mid);sentKnown.Add(mid);
                        } else {
                            if (projectOriginals) {
                                if (sentKnown.Contains(mid)) continue;
                                Dictionary<string,object> outgoing = null;
                                try { outgoing = projectSends.Match(mail, mid); } catch (COMException) {}
                                catch (Microsoft.CSharp.RuntimeBinder.RuntimeBinderException) {}
                                if (outgoing != null) {
                                    AddMessageLocation(mail, outgoing);
                                    if(includeText) AddMessageText(mail,outgoing,shareText);
                                    if (sentKnown.Add(mid)) result.Add(outgoing);
                                    known.Add(mid);
                                }
                                continue;
                            }
                            if (projectSends != null && sentKnown.Contains(mid)) continue;
                            string incomingKey=Hash(mid.Length>0?mid:Hash((string)mail.EntryID));
                            bool refreshing = seen.Contains(incomingKey);
                            bool refreshText=includeText && textKeys.Contains(incomingKey);
                            bool recheckDecision=classifier!=null && classifier.Recheck.Contains(incomingKey);
                            string folderKey=incomingKey+"|"+folderOutcome;
                            bool recheckFolder=folderOutcome.Length>0 && observedFolderDecisions.Add(folderKey)
                                && !folderDecisions.Contains(folderKey);
                            if(refreshing && !refreshText && !recheckDecision && !recheckFolder && (projectSends == null || !projectReviews.Remove(incomingKey)))continue;
                            string sender=Sender(mail), subject=(string)mail.Subject ?? "";
                            List<string> parents=MessageIds(Header(mail,"0x1042"));
                            parents.AddRange(MessageIds(Header(mail,"0x1039")));
                            bool knownParent=parents.Any(parent=>known.Contains(parent));
                            bool related=refreshText || recheckDecision || knownParent ||
                                (!sentFollowups && (pairs.Contains(sender+"|"+NormalSubject(subject)) ||
                                   priorRecipients != null && priorRecipients.Contains(sender)));
                            if(!related)continue;
                            Dictionary<string,object> reply = ReadReply(mail,mailbox);
                            if (projectSends != null) {
                                reply["source"] = sentFollowups ? "sent_folder" : "project_folder";
                                try { projectSends.AddReplyEvidence(mail,reply); } catch (COMException) {}
                                catch (Microsoft.CSharp.RuntimeBinder.RuntimeBinderException) {}
                            }
                            if (sentFollowups) {
                                if (!reply.ContainsKey("project_sent_at")) continue;
                                reply["received_at"] = reply["project_sent_at"];
                            }
                            if(includeText && (!shareText || refreshText || knownParent || pairs.Contains(sender+"|"+NormalSubject(subject))))
                                AddMessageText(mail,reply,shareText);
                            if (recheckFolder && !reply.ContainsKey("project_recipients") &&
                                    !Object.Equals(reply["automatic"], true) && !Object.Equals(reply["delivery_failure"], true)) {
                                reply["folder_outcome"] = folderOutcome;
                            }
                            if (classifier != null && mid.Length > 0 && targets.Contains(sender)
                                    && !Object.Equals(reply["automatic"], true) && !Object.Equals(reply["delivery_failure"], true)) {
                                try { reply["reply_decision"] = classifier.Classify((string)mail.Body); }
                                catch (COMException) {} catch (Microsoft.CSharp.RuntimeBinder.RuntimeBinderException) {}
                            }
                            if (refreshing && !reply.ContainsKey("project_recipients") && !reply.ContainsKey("message_text")
                                    && !reply.ContainsKey("shared_message_text") && !reply.ContainsKey("reply_decision")
                                    && !reply.ContainsKey("folder_outcome")) continue;
                            result.Add(reply);
                            seen.Add(incomingKey);
                            if (classifier != null) classifier.Recheck.Remove(incomingKey);
                            if (textKeys != null) textKeys.Remove(incomingKey);
                            if(mid.Length>0)known.Add(mid);
                        }
                    } catch (COMException) { limited=true; }
                    catch (Microsoft.CSharp.RuntimeBinder.RuntimeBinderException) {}
                    finally { Release(mail); }
                }
            } finally { Release(items); }
        }
    }

    public sealed class ReplyTracker : ApplicationContext {
        static readonly string Config=Path.Combine(ProtocolInstaller.Folder,"reply-tracking.bin");
        static readonly byte[] Entropy=Encoding.UTF8.GetBytes("PRISM.Outlook.Replies.v1");
        const string WakeEvent=@"Local\PRISM.OutlookHelper.Replies.Wake";
        const string CheckEvent=@"Local\PRISM.OutlookHelper.Replies.Check";
        const string ScanMutex=@"Local\PRISM.OutlookHelper.Replies.Scan";
        internal static string ShutdownEventName(int processId) {
            return @"Local\PRISM.OutlookHelper.Replies.Exit." + processId.ToString(CultureInfo.InvariantCulture);
        }
        readonly NotifyIcon icon; readonly System.Windows.Forms.Timer timer;
        TrackingConnection connection; bool busy, choosing;
        readonly ToolStripMenuItem status;
        static bool TakeMutex(Mutex mutex,int milliseconds) {
            try { return mutex.WaitOne(milliseconds); } catch(AbandonedMutexException) { return true; }
        }
        static TrackingConnection Save(TrackingConnection value,bool folderOnly=false) {
            using(var mutex=new Mutex(false,@"Local\PRISM.OutlookHelper.Replies.Settings")) {
                if(!TakeMutex(mutex,5000))throw new Exception("Outlook settings are in use.");
                string temp=Config+"."+Guid.NewGuid().ToString("N")+".writing";
                try {
                    if(folderOnly) {
                        var current=Load();
                        if(current.device_id!=value.device_id || !current.stores.Contains(value.incoming_folder_store))
                            throw new Exception("This Outlook mailbox is no longer connected.");
                        current.incoming_folder_id=value.incoming_folder_id;
                        current.incoming_folder_store=value.incoming_folder_store;
                        current.incoming_folder_path=value.incoming_folder_path;
                        value=current;
                    }
                    Directory.CreateDirectory(ProtocolInstaller.Folder);
                    byte[] raw=Encoding.UTF8.GetBytes(TrackingWire.Json().Serialize(value));
                    File.WriteAllBytes(temp,ProtectedData.Protect(raw,Entropy,DataProtectionScope.CurrentUser));
                    if(File.Exists(Config))File.Replace(temp,Config,null);else File.Move(temp,Config);
                    return value;
                } finally {
                    mutex.ReleaseMutex();
                    if(File.Exists(temp))File.Delete(temp);
                }
            }
        }
        internal static TrackingConnection Load() {
            byte[] raw=ProtectedData.Unprotect(File.ReadAllBytes(Config),Entropy,DataProtectionScope.CurrentUser);
            return TrackingWire.Json().Deserialize<TrackingConnection>(Encoding.UTF8.GetString(raw));
        }
        public static void RemoveStartup() {
            using(var key=Registry.CurrentUser.OpenSubKey(@"Software\Microsoft\Windows\CurrentVersion\Run",true)) {
                string expected="\""+Path.Combine(ProtocolInstaller.Folder,ProtocolInstaller.Filename)+"\" --track-resume";
                if(key!=null && String.Equals(key.GetValue("PRISMOutlookReplies") as string,expected,StringComparison.OrdinalIgnoreCase))key.DeleteValue("PRISMOutlookReplies",false);
            }
        }
        public static int Run(string uri, string requestedDevice=null, bool openFolders=false,
                ReplyScanScope scope=ReplyScanScope.Configured) {
            using(var wake=new EventWaitHandle(false,EventResetMode.AutoReset,WakeEvent))
            using(var checkRequested=new EventWaitHandle(false,EventResetMode.AutoReset,CheckEvent))
            using(var inboxRequested=new EventWaitHandle(false,EventResetMode.AutoReset,CheckEvent+".Inbox"))
            using(var folderRequested=new EventWaitHandle(false,EventResetMode.AutoReset,CheckEvent+".Folder"))
            using(var sentRequested=new EventWaitHandle(false,EventResetMode.AutoReset,CheckEvent+".Sent"))
            using(var mutex=new Mutex(false,@"Local\PRISM.OutlookHelper.Replies")) {
                var scans=new[]{checkRequested,inboxRequested,folderRequested,sentRequested};
                var requested=scans[(int)scope];
                TrackingConnection next=null;
                if(uri!=null) {
                    next=TrackingWire.Decode(uri);
                    string destination = TrackingWire.Online(next) ? "online PRISM" : "local PRISM";
                    string detail = TrackingWire.Online(next) ? "PRISM saves matched email text for users who have Track replies access." :
                        "Local PRISM receives matching message details and plain-text email content.";
                    if(MessageBox.Show("Connect reply tracking to " + destination + "?\n\nYou will choose which Outlook mailboxes and folders to scan. " + detail + " Attachments are excluded. Sending stays in Outlook.","PRISM reply tracking",MessageBoxButtons.OKCancel,MessageBoxIcon.Information)!=DialogResult.OK)return 0;
                    Save(next);
                } else if (requestedDevice != null) {
                    next=Load();
                    if (next == null || next.device_id != requestedDevice ||
                            !openFolders && (next.stores == null || next.stores.Length == 0))
                        throw new Exception("Connect this PRISM instance in the Windows helper and select mailboxes.");
                }
                bool acquired;try{acquired=mutex.WaitOne(0);}catch(AbandonedMutexException){acquired=true;}
                if(!acquired) {
                    if(next!=null)(requestedDevice == null || openFolders ? wake : requested).Set();
                    return 0;
                }
                try {
                    using (var current = Process.GetCurrentProcess())
                    using (var shutdown = new EventWaitHandle(false, EventResetMode.AutoReset, ShutdownEventName(current.Id))) {
                        if (requestedDevice != null && !openFolders) requested.Set();
                        Application.Run(new ReplyTracker(next ?? Load(), wake, scans, shutdown, openFolders));
                    }
                } finally { mutex.ReleaseMutex(); }
                return 0;
            }
        }
        ReplyTracker(TrackingConnection value, EventWaitHandle wake, EventWaitHandle[] scans,
                EventWaitHandle shutdown, bool openFolders) {
            connection=value;
            RemoveStartup();
            var menu=new ContextMenuStrip();status=new ToolStripMenuItem("Ready for Sync replies in PRISM"){Enabled=false};menu.Items.Add(status);
            menu.Items.Add("Choose mailboxes and folders",null,(s,e)=>Choose());
            menu.Items.Add("Exit reply tracker",null,(s,e)=>ExitThread());
            icon=new NotifyIcon{Icon=System.Drawing.SystemIcons.Information,Text="PRISM reply tracking",ContextMenuStrip=menu,Visible=true};
            icon.DoubleClick+=(s,e)=>Choose();
            timer=new System.Windows.Forms.Timer{Interval=1000};timer.Tick+=(s,e)=>{
                if(choosing || busy)return;
                if(shutdown.WaitOne(0)){ExitThread();return;}
                if(wake.WaitOne(0)){connection=Load();Choose();}
                for(int index=0;index<scans.Length;index++) {
                    if(scans[index].WaitOne(0)) { Check((ReplyScanScope)index); break; }
                }};timer.Start();
            if(openFolders || connection.stores==null || connection.stores.Length==0)Choose();
        }
        bool Choose(bool requireFolder=false) {
            if(choosing || busy)return false;
            choosing=true;
            dynamic app=null, session=null, stores=null;
            try {
                var savedConnection=Load();
                if(savedConnection.device_id!=connection.device_id)return false;
                connection=savedConnection;
                app=OpenOutlookForSync();session=app.Session;stores=session.Stores;
                int unavailable;
                var mailboxes=OutlookReplyScanner.ReadMailboxes(stores,out unavailable);
                if(mailboxes.Count==0) {
                    MessageBox.Show("Outlook Classic is open, but no mailboxes could be loaded. Check that your Outlook account and data files are accessible, then choose mailboxes again.","PRISM reply tracking");
                    return false;
                }
                using(var form=new Form{Text="PRISM reply tracking — mailboxes and folders",Width=620,Height=485,
                        MinimumSize=new System.Drawing.Size(590,440),StartPosition=FormStartPosition.CenterScreen}) {
                    var layout=new TableLayoutPanel{Dock=DockStyle.Fill,RowCount=6,ColumnCount=1,Padding=new Padding(14)};
                    for(int row=0;row<layout.RowCount;row++)
                        layout.RowStyles.Add(row==1 ? new RowStyle(SizeType.Percent,100) : new RowStyle(SizeType.AutoSize));
                    string explanation = "Select the mailboxes for PRISM sync. Sent Items is checked in each selected mailbox. Save a folder here if you want to choose it in PRISM when you sync. Checks cover the latest 30 days. " +
                        (TrackingWire.Online(connection) ? "Online sync saves matching message details." :
                            "Local sync saves the plain text of matched emails.") + " Attachments stay in Outlook.";
                    if(unavailable>0) explanation += "\n\nOutlook could not open " + unavailable + (unavailable==1 ? " mailbox store." : " mailbox stores.") + " The available mailboxes are listed below.";
                    layout.Controls.Add(new Label{Text=explanation,AutoSize=true,MaximumSize=new System.Drawing.Size(550,0)},0,0);
                    var list=new CheckedListBox{Dock=DockStyle.Fill,CheckOnClick=true};var ids=new List<string>();
                    foreach(var mailbox in mailboxes) {
                        ids.Add(mailbox.Key);
                        list.Items.Add(mailbox.Value,Array.IndexOf(connection.stores ?? new string[0],mailbox.Key)>=0);
                    }
                    var sub=new CheckBox{Text="Include Inbox subfolders",Checked=connection.subfolders,AutoSize=true};
                    var folderOnly=new CheckBox{Text="Limit incoming replies to the selected folder and its subfolders",
                        Checked=requireFolder || connection.selected_folder_only,Enabled=!requireFolder,AutoSize=true};
                    var picker=new Button{Text="Choose Outlook folder…",AutoSize=true};
                    string folderId=connection.incoming_folder_id, folderStore=connection.incoming_folder_store;
                    var path=new TextBox{Text=connection.incoming_folder_path ?? "",ReadOnly=true,Dock=DockStyle.Fill,
                        AccessibleName="Selected Outlook folder"};
                    var folderRow=new TableLayoutPanel{AutoSize=true,Dock=DockStyle.Top,ColumnCount=2,RowCount=1,Margin=new Padding(0,3,0,3)};
                    folderRow.ColumnStyles.Add(new ColumnStyle(SizeType.AutoSize));
                    folderRow.ColumnStyles.Add(new ColumnStyle(SizeType.Percent,100));
                    folderRow.Controls.Add(picker,0,0);folderRow.Controls.Add(path,1,0);
                    Action updateMode=()=>{sub.Enabled=!folderOnly.Checked;};
                    folderOnly.CheckedChanged+=(s,e)=>updateMode();
                    updateMode();
                    picker.Click+=(s,e)=>{
                        dynamic chosen=null;
                        try {
                            chosen=session.PickFolder();
                            if(chosen==null)return;
                            string id=(string)chosen.EntryID, storeId=(string)chosen.StoreID;
                            if((int)chosen.DefaultItemType!=0 || String.IsNullOrEmpty(id) || !ids.Contains(storeId)) {
                                MessageBox.Show(form,"Choose a mail folder from one of the Outlook mailboxes listed here.","PRISM reply tracking");
                                return;
                            }
                            path.Text=(string)chosen.FolderPath;
                            folderId=id;folderStore=storeId;
                        } catch(COMException) {
                            MessageBox.Show(form,"Outlook could not open the folder picker. Check Outlook Classic and try again.","PRISM reply tracking");
                        } finally { OutlookReplyScanner.Release(chosen);form.Activate(); }
                    };
                    var save=new Button{Text="Save scan settings",AutoSize=true};
                    var cancel=new Button{Text="Cancel",AutoSize=true,DialogResult=DialogResult.Cancel};
                    var controls=new FlowLayoutPanel{AutoSize=true,Dock=DockStyle.Top};
                    controls.Controls.Add(save);controls.Controls.Add(cancel);
                    save.Click+=(s,e)=>{
                        var selected=new List<string>();
                        for(int i=0;i<ids.Count;i++)if(list.GetItemChecked(i))selected.Add(ids[i]);
                        bool changedFolder=!String.Equals(folderId,connection.incoming_folder_id,StringComparison.Ordinal) ||
                            !String.Equals(folderStore,connection.incoming_folder_store,StringComparison.Ordinal);
                        if(selected.Count==0 || (folderOnly.Checked || changedFolder) &&
                                (String.IsNullOrEmpty(folderId) || !selected.Contains(folderStore))) {
                            string message=selected.Count==0 ? "Select at least one mailbox." :
                                "Choose an Outlook folder and select its mailbox in the list above.";
                            MessageBox.Show(form,message,"PRISM reply tracking");
                            return;
                        }
                        connection.stores=selected.ToArray();connection.subfolders=sub.Checked;
                        if(!requireFolder)connection.selected_folder_only=folderOnly.Checked;
                        connection.incoming_folder_id=folderId;connection.incoming_folder_store=folderStore;
                        connection.incoming_folder_path=path.Text;
                        Save(connection);form.DialogResult=DialogResult.OK;
                    };
                    layout.Controls.Add(list,0,1);layout.Controls.Add(folderOnly,0,2);layout.Controls.Add(folderRow,0,3);
                    layout.Controls.Add(sub,0,4);layout.Controls.Add(controls,0,5);
                    form.Controls.Add(layout);form.AcceptButton=save;form.CancelButton=cancel;
                    bool saved=form.ShowDialog()==DialogResult.OK;
                    if(saved && !requireFolder) ReportReady();
                    return saved;
                }
            } catch (Exception error) { MessageBox.Show("Could not load Outlook Classic mailboxes. Check your Outlook profile and sign-in, then use the PRISM tray icon to choose mailboxes again. Error code: 0x" + error.HResult.ToString("X8"),"PRISM reply tracking"); }
            finally {OutlookReplyScanner.Release(stores);OutlookReplyScanner.Release(session);OutlookReplyScanner.Release(app);choosing=false;}
            return false;
        }
        void ReportReady() {
            try {
                WriteReport(connection,new List<Dictionary<string,object>>(),"Ready to sync replies",false,ready:true);
                status.Text="Ready for Sync replies in PRISM";
            } catch {
                status.Text="Scan settings saved. PRISM could not receive the connection check.";
            }
        }
        static void WriteReport(TrackingConnection connection,List<Dictionary<string,object>> items,string message,
                bool limited, bool cancelled=false, bool ready=false, string scanRequest=null, string scanState=null, bool final=true) {
            if (TrackingWire.Online(connection)) {
                items.Sort((a,b) => {
                    bool aSent = TrackingWire.Text(a,"kind") == "sent", bSent = TrackingWire.Text(b,"kind") == "sent";
                    if (aSent != bSent) return aSent ? -1 : 1;
                    string field = aSent ? "sent_at" : "received_at";
                    return String.CompareOrdinal(TrackingWire.Text(a,field), TrackingWire.Text(b,field));
                });
                int sharedBatchSize=items.Any(item=>item.ContainsKey("shared_message_text")) ? 12 : 100;
                for(int offset=0;offset<Math.Max(1,items.Count);offset+=sharedBatchSize) {
                    var batch=items.GetRange(offset,Math.Min(sharedBatchSize,items.Count-offset));
                    var result=TrackingWire.Exchange(connection, "report", batch, final && offset+batch.Count>=items.Count, limited, cancelled, ready,
                        scanRequest:scanRequest,scanState:scanState,scanStatus:message);
                    if (!result.ContainsKey("received")) throw new Exception("PRISM did not acknowledge the report");
                }
                return;
            }
            // Keep batches bounded; Python imports all Sent Items evidence before reply matching.
            int limit=items.Any(item=>item.ContainsKey("message_text")) ? 12 : 100;
            string scan = Guid.NewGuid().ToString("N").Substring(0,28);
            for(int offset=0;offset<Math.Max(1,items.Count);offset+=limit){var batch=items.GetRange(offset,Math.Min(limit,items.Count-offset));
                var report=new{version=1,helper_version=TrackingWire.HelperVersion,device_id=connection.device_id,items=batch,status=message,
                    complete=final && offset+batch.Count>=items.Count,ready=ready,scan_request=scanRequest,scan_state=scanState};
                WriteLocalReport(connection,report,scan+(offset/limit).ToString("x4"));}
        }
        static void WriteLocalReport(TrackingConnection connection,object report,string id) {
            TrackingWire.ValidatePath(connection.work_path);
            string folder=Path.Combine(Path.GetDirectoryName(connection.work_path),"outbox");Directory.CreateDirectory(folder);
            if((File.GetAttributes(folder)&FileAttributes.ReparsePoint)!=0)throw new Exception("Redirected output folder rejected");
            if(Directory.GetFiles(folder,"*.json").Length>100)throw new Exception("Start PRISM to import queued replies");
            string path=Path.Combine(folder,id+".json"),temp=path+".writing";
            File.WriteAllText(temp,TrackingWire.Pack(report,connection.secret),new UTF8Encoding(false));File.Move(temp,path);
        }
        static byte[] FolderEntropy(TrackingConnection connection) {
            return Encoding.UTF8.GetBytes("PRISM Outlook folder:"+connection.device_id);
        }
        static void CollectFolders(dynamic parent,string storeId,TrackingConnection connection,
                List<Dictionary<string,object>> result,ref int visited,int depth=0) {
            if(depth>20)return;
            dynamic children=null;
            try {
                children=parent.Folders;
                int count=(int)children.Count;
                for(int i=1;i<=count && result.Count<400 && visited<1200;i++) {
                    dynamic folder=null;
                    try {
                        visited++;
                        folder=children.Item(i);
                        if((int)folder.DefaultItemType==0 && (string)folder.StoreID==storeId) {
                            string entry=(string)folder.EntryID;
                            string label=((string)folder.FolderPath).TrimStart('\\').Replace("\\"," → ");
                            byte[] raw=Encoding.UTF8.GetBytes(entry+"\n"+storeId);
                            string token=Convert.ToBase64String(ProtectedData.Protect(raw,FolderEntropy(connection),
                                DataProtectionScope.CurrentUser)).TrimEnd('=').Replace('+','-').Replace('/','_');
                            if(!String.IsNullOrEmpty(entry) && label.Length>0 && token.Length<=4096)
                                result.Add(new Dictionary<string,object>{{"label",label.Substring(0,Math.Min(label.Length,500))},
                                    {"choice",token},{"saved",connection.incoming_folder_id==entry && connection.incoming_folder_store==storeId}});
                        }
                        CollectFolders(folder,storeId,connection,result,ref visited,depth+1);
                    } catch(COMException) { }
                    finally { OutlookReplyScanner.Release(folder); }
                }
            } catch(COMException) { }
            finally { OutlookReplyScanner.Release(children); }
        }
        internal static List<Dictionary<string,object>> ListFolders(TrackingConnection connection,object application) {
            var result=new List<Dictionary<string,object>>();
            dynamic app=application;
            dynamic session=null,stores=null;
            try {
                session=app.Session;stores=session.Stores;
                int visited=0;
                for(int i=1;i<=(int)stores.Count && result.Count<400 && visited<1200;i++) {
                    dynamic store=null,root=null;
                    try {
                        store=stores.Item(i);string storeId=(string)store.StoreID;
                        if(!connection.stores.Contains(storeId))continue;
                        root=store.GetRootFolder();
                        CollectFolders(root,storeId,connection,result,ref visited);
                    } catch(COMException) { }
                    finally { OutlookReplyScanner.Release(root);OutlookReplyScanner.Release(store); }
                }
            } finally { OutlookReplyScanner.Release(stores);OutlookReplyScanner.Release(session); }
            return result;
        }
        static void PublishFolders(TrackingConnection connection,object app,string request) {
            var result=ListFolders(connection,app);
            if(TrackingWire.Online(connection))
                TrackingWire.Exchange(connection,"folders",result,folderRequest:request);
            else
                WriteLocalReport(connection,new{version=1,helper_version=TrackingWire.HelperVersion,device_id=connection.device_id,folder_request=request,items=result},
                    Guid.NewGuid().ToString("N"));
        }
        internal static bool SelectFolder(TrackingConnection connection,object application,string token) {
            byte[] raw=ProtectedData.Unprotect(TrackingWire.DecodeUrl(token),FolderEntropy(connection),DataProtectionScope.CurrentUser);
            string[] ids=Encoding.UTF8.GetString(raw).Split('\n');
            if(ids.Length!=2 || String.IsNullOrEmpty(ids[0]) || !connection.stores.Contains(ids[1]))return false;
            dynamic app=application;
            dynamic session=null,folder=null;
            try {
                session=app.Session;folder=session.GetFolderFromID(ids[0],ids[1]);
                if(folder==null || (int)folder.DefaultItemType!=0 || (string)folder.StoreID!=ids[1])return false;
                connection.incoming_folder_id=ids[0];connection.incoming_folder_store=ids[1];
                connection.incoming_folder_path=(string)folder.FolderPath;
                return true;
            } catch(COMException) { return false; }
            finally { OutlookReplyScanner.Release(folder);OutlookReplyScanner.Release(session); }
        }
        public static int RunFolderAction(string uri) {
            var connection=Load();
            var packet=TrackingWire.DecodeFolderAction(uri,connection,DateTime.UtcNow);
            string action=TrackingWire.Text(packet,"action");
            if(action=="check") return RunRequestedScan(connection,packet);
            if(action=="list") {
                TrackingWire.ReadWork(connection);
                object app=OpenOutlookForSync();
                try { PublishFolders(connection,app,TrackingWire.Text(packet,"request")); }
                finally { OutlookReplyScanner.Release(app); }
                return 0;
            }
            using(var mutex=new Mutex(false,ScanMutex)) {
                if(!TakeMutex(mutex,30000))throw new Exception("Another Outlook scan is in progress.");
                object app=null;
                try {
                    var work=TrackingWire.ReadWork(connection);
                    app=OpenOutlookForSync();
                    if(!SelectFolder(connection,app,TrackingWire.Text(packet,"choice"))) {
                        WriteReport(connection,new List<Dictionary<string,object>>(),
                            "Connected; the selected folder or Sent Items could not be fully checked. Review your scan settings.",true);
                        return 1;
                    }
                    connection=Save(connection,folderOnly:true);
                    ScanAndReport(connection,app,work,ReplyScanScope.Folder);
                } finally { OutlookReplyScanner.Release(app);mutex.ReleaseMutex(); }
            }
            return 0;
        }

        static int RunRequestedScan(TrackingConnection connection, IDictionary<string,object> packet) {
            string request=TrackingWire.Text(packet,"request"), requestedScope=TrackingWire.Text(packet,"scope");
            var scope=requestedScope=="sent" ? ReplyScanScope.Sent : requestedScope=="folder" ? ReplyScanScope.Folder : ReplyScanScope.Inbox;
            int days=Int32.Parse(TrackingWire.Text(packet,"days"),CultureInfo.InvariantCulture);
            string problem="Another Outlook scan is still running. Wait for it to finish and try again.";
            object app=null;
            using(var mutex=new Mutex(false,ScanMutex)) {
                bool acquired=false;
                try {
                    acquired=TakeMutex(mutex,30000);
                    if(!acquired) throw new InvalidOperationException(problem);
                    problem="The Windows helper could not reach PRISM. Check the connection and retry.";
                    WriteReport(connection,new List<Dictionary<string,object>>(),"Opening Outlook Classic",false,
                        scanRequest:request,scanState:"scanning",final:false);
                    problem="No Outlook mailboxes are selected in the Windows helper. Select a mailbox and retry.";
                    if(connection.stores==null || connection.stores.Length==0) throw new InvalidOperationException(problem);
                    problem="Outlook Classic could not open. Check that it is installed and signed in.";
                    app=OpenOutlookForSync();
                    if(scope==ReplyScanScope.Folder) {
                        problem="The selected Outlook folder is unavailable. Select the folder again and retry.";
                        if(!SelectFolder(connection,app,TrackingWire.Text(packet,"choice")))
                            throw new InvalidOperationException(problem);
                    }
                    problem="The Windows helper could not get its scan instructions from PRISM. Check the connection and retry.";
                    var work=TrackingWire.ReadWork(connection);
                    problem="The Outlook scan was interrupted or PRISM could not receive the results. Check the connection and retry.";
                    ScanAndReport(connection,app,work,scope,request,days);
                    return 0;
                } catch (Exception) {
                    try {
                        WriteReport(connection,new List<Dictionary<string,object>>(),problem,false,scanRequest:request,scanState:"failed");
                    } catch { MessageBox.Show(problem,"PRISM reply tracking",MessageBoxButtons.OK,MessageBoxIcon.Warning); }
                    return 1;
                } finally {
                    OutlookReplyScanner.Release(app);
                    if(acquired)mutex.ReleaseMutex();
                }
            }
        }
        const string OutlookProgId = "Outlook.Application";

        static object RunningOutlook() {
            try { return Marshal.GetActiveObject(OutlookProgId); }
            catch (COMException error) {
                if (error.ErrorCode == unchecked((int)0x800401E3)) return null;
                throw;
            }
        }

        static object ActivateOutlook() {
            Type type = Type.GetTypeFromProgID(OutlookProgId);
            if (type == null) throw new InvalidOperationException("Outlook Classic is required.");
            return Activator.CreateInstance(type);
        }

        static void StartClassicOutlookIfClosed() {
            using (var current = Process.GetCurrentProcess()) {
                var outlookProcesses = Process.GetProcessesByName("OUTLOOK");
                try {
                    foreach (var process in outlookProcesses) {
                        try { if (process.SessionId == current.SessionId) return; }
                        catch (InvalidOperationException) { /* Outlook exited during the check. */ }
                    }
                } finally {
                    foreach (var process in outlookProcesses) process.Dispose();
                }
            }
            foreach (var view in new[] { RegistryView.Registry64, RegistryView.Registry32 }) {
                using (var machine = RegistryKey.OpenBaseKey(RegistryHive.LocalMachine, view))
                using (var key = machine.OpenSubKey(@"Software\Microsoft\Windows\CurrentVersion\App Paths\OUTLOOK.EXE")) {
                    string path = key == null ? null : key.GetValue("") as string;
                    if (String.IsNullOrWhiteSpace(path)) continue;
                    path = path.Trim().Trim('"');
                    if (!Path.IsPathRooted(path) || !String.Equals(Path.GetFileName(path), "OUTLOOK.EXE",
                            StringComparison.OrdinalIgnoreCase) || !File.Exists(path)) continue;
                    try {
                        using (Process.Start(new ProcessStartInfo(path) { UseShellExecute = false })) { }
                        return;
                    } catch (System.ComponentModel.Win32Exception) {
                        // COM activation can still start Outlook if this App Paths entry is unusable.
                    }
                }
            }
        }

        static void EnsureOutlookWindow(dynamic app) {
            dynamic session = null, inbox = null, explorer = null;
            try {
                explorer = app.ActiveExplorer();
                if (explorer == null) {
                    // Access the default Inbox to initialise the configured profile.
                    session = app.GetNamespace("MAPI");
                    inbox = session.GetDefaultFolder(6);
                    inbox.Display();
                }
            } finally {
                OutlookReplyScanner.Release(explorer);
                OutlookReplyScanner.Release(inbox);
                OutlookReplyScanner.Release(session);
            }
        }

        static bool OutlookStarting(COMException error) {
            switch (unchecked((uint)error.ErrorCode)) {
                case 0x80010001: // RPC_E_CALL_REJECTED
                case 0x80010108: // RPC_E_DISCONNECTED
                case 0x8001010A: // RPC_E_SERVERCALL_RETRYLATER
                case 0x800706BA: // RPC server unavailable
                case 0x80080005: // CO_E_SERVER_EXEC_FAILURE
                    return true;
                default:
                    return false;
            }
        }

        internal static object OpenOutlookForSync() {
            return OpenOutlookForSync(RunningOutlook, StartClassicOutlookIfClosed,
                ActivateOutlook, app => EnsureOutlookWindow(app), () => Thread.Sleep(750));
        }

        internal static object OpenOutlookForSync(Func<object> attach, Action launch,
                Func<object> activate, Action<object> ensureWindow, Action wait) {
            const int startupRetries = 40;
            bool launchAttempted = false;
            for (int attempt = 0; ; attempt++) {
                object app = null;
                try {
                    app = attach();
                    if (app == null) {
                        if (!launchAttempted) {
                            launchAttempted = true;
                            launch();
                        }
                        app = activate();
                    }
                    ensureWindow(app);
                    return app;
                } catch (COMException error) {
                    OutlookReplyScanner.Release(app);
                    if (!OutlookStarting(error) || attempt >= startupRetries) throw;
                } catch {
                    OutlookReplyScanner.Release(app);
                    throw;
                }
                wait();
            }
        }
        void Check(ReplyScanScope scope) {
            if(busy || connection.stores==null || connection.stores.Length==0)return;
            object app=null;
            try {
                var saved=Load();
                if(saved.device_id!=connection.device_id)return;
                connection=saved;
                bool cancelled=scope==ReplyScanScope.Folder && !connection.HasSavedFolder() && !Choose(requireFolder:true);
                busy=true;
                using(var mutex=new Mutex(false,ScanMutex)) {
                    if(!TakeMutex(mutex,30000))throw new Exception("Another Outlook scan is in progress.");
                    try {
                        if(cancelled) {
                            status.Text="Outlook folder selection cancelled.";
                            WriteReport(connection,new List<Dictionary<string,object>>(),status.Text,false,true);
                            return;
                        }
                        status.Text="Opening Outlook Classic…";
                        try {
                            app=OpenOutlookForSync();
                        } catch (Exception) {
                            status.Text="Could not open Outlook Classic. Check that it is installed and signed in.";
                            icon.ShowBalloonTip(8000,"PRISM reply tracking",status.Text,ToolTipIcon.Warning);
                            return;
                        }
                        var work=TrackingWire.ReadWork(connection);
                        status.Text=scope==ReplyScanScope.Sent ? "Checking Outlook Sent Items…"
                            : connection.ScanFolderOnly(scope) ? "Checking the selected Outlook folder and Sent Items…" : "Checking selected mailboxes…";
                        status.Text=ScanAndReport(connection,app,work,scope);
                        icon.Text="PRISM replies checked "+DateTime.Now.ToString("HH:mm");
                    } finally { mutex.ReleaseMutex(); }
                }
            } catch {status.Text=TrackingWire.Online(connection) ?
                "Online PRISM sync unavailable. Check your connection or reconnect in Settings." :
                "Waiting for local PRISM. Start PRISM or reconnect in Settings.";}
            finally {OutlookReplyScanner.Release(app);busy=false;}
        }
        static string ScanAndReport(TrackingConnection connection,object app,IDictionary<string,object> work,ReplyScanScope scope,
                string scanRequest=null, int days=30) {
            bool limited;
            var records=OutlookReplyScanner.Scan(app,connection,work,out limited,scope,days);
            string message=scope==ReplyScanScope.Sent
                ? (limited ? "Connected; Sent Items could not be fully checked. Review your scan settings."
                           : "Connected; checked Outlook Sent Items")
                : connection.ScanFolderOnly(scope)
                ? (limited ? "Connected; the selected folder or Sent Items could not be fully checked. Review your scan settings."
                           : "Connected; checked the selected Outlook folder and Sent Items")
                : (limited ? "Connected; scan limit or a folder restriction was reached — some messages may need manual review"
                           : "Connected; checked selected Outlook mailboxes");
            if(work.ContainsKey("work_limited") && Object.Equals(work["work_limited"],true)) {
                limited=true;
                message="The invitation limit was reached. Some potential matches could not be checked.";
            }
            WriteReport(connection,records,message,limited,scanRequest:scanRequest,scanState:limited?"partial":"complete");
            return message;
        }
        protected override void ExitThreadCore(){timer.Stop();timer.Dispose();icon.Visible=false;icon.Dispose();base.ExitThreadCore();}
    }

    public static class Program {
        const string Title = "PRISM Outlook Helper " + TrackingWire.HelperVersion;
        [STAThread]
        public static int Main(string[] args) {
            Application.EnableVisualStyles();
            bool setup = args.Length == 0 || (args.Length == 1 && (args[0] == "--install" || args[0] == "--uninstall"));
            try {
                if (args.Length == 0 || (args.Length == 1 && args[0] == "--install")) {
                    string prompt = "Install or update PRISM Outlook Helper for your Windows account?\n\nRequires classic Outlook for Windows. No administrator access is needed.\n\nThe installer closes the running PRISM Outlook Helper. If a reply sync is interrupted, select Sync replies in PRISM after the update.";
                    if (MessageBox.Show(prompt, Title, MessageBoxButtons.OKCancel, MessageBoxIcon.Information) != DialogResult.OK) return 0;
                    ProtocolInstaller.Install(Assembly.GetExecutingAssembly().Location, ProtocolInstaller.Folder, ProtocolInstaller.ClassesRoot);
                    File.WriteAllText(Path.Combine(ProtocolInstaller.Folder, "Uninstall.cmd"), "@echo off\r\n\"%~dp0" + ProtocolInstaller.Filename + "\" --uninstall\r\n", Encoding.ASCII);
                    MessageBox.Show("Installed. Return to PRISM and choose Open in Outlook. Allow your browser to open PRISM Outlook Helper when prompted.\n\nTo uninstall, run Uninstall.cmd in:\n" + ProtocolInstaller.Folder, Title);
                    return 0;
                }
                if (args.Length == 1 && args[0] == "--uninstall") {
                    if (MessageBox.Show("Remove PRISM's Open in Outlook integration for your Windows account?", Title, MessageBoxButtons.OKCancel) != DialogResult.OK) return 0;
                    ProtocolInstaller.Uninstall(ProtocolInstaller.Folder, ProtocolInstaller.ClassesRoot);
                    ReplyTracker.RemoveStartup();
                    MessageBox.Show("Integration removed. You can delete the OutlookHelper folder after closing this window.", Title);
                    return 0;
                }
            if (args.Length == 1 && args[0] == "--track-resume") { ReplyTracker.RemoveStartup(); return 0; }
                if (args.Length == 1 && args[0].StartsWith(TrackingWire.MessagePrefix, StringComparison.Ordinal)) {
                    try {
                        var connection = ReplyTracker.Load();
                        var message = TrackingWire.DecodeMessage(args[0], connection, DateTime.UtcNow);
                        Type type = Type.GetTypeFromProgID("Outlook.Application");
                        if (type == null) throw new Exception("Open Outlook Classic.");
                        object outlook = Activator.CreateInstance(type);
                        try { OutlookReplyScanner.OpenMessage(outlook, connection, message); }
                        finally { OutlookReplyScanner.Release(outlook); }
                        return 0;
                    } catch (Exception) {
                        MessageBox.Show("Outlook could not open this email. Check the selected mailboxes and refresh Track replies, then try again.",
                            Title, MessageBoxButtons.OK, MessageBoxIcon.Warning);
                        return 1;
                    }
                }
                if (args.Length == 1 && args[0].StartsWith(TrackingWire.SyncPrefix, StringComparison.Ordinal)) {
                    ReplyScanScope scope;
                    string device=TrackingWire.SyncDevice(args[0],out scope);
                    return ReplyTracker.Run(null,device,scope:scope);
                }
                if (args.Length == 1 && args[0].StartsWith(TrackingWire.FolderSettingsPrefix, StringComparison.Ordinal))
                    return ReplyTracker.Run(null, TrackingWire.FolderSettingsDevice(args[0]), openFolders:true);
                if (args.Length == 1 && args[0].StartsWith(TrackingWire.FolderActionPrefix, StringComparison.Ordinal))
                    return ReplyTracker.RunFolderAction(args[0]);
                if (args.Length == 1 && args[0].StartsWith("prism-outlook://track/?data=", StringComparison.Ordinal))
                    return ReplyTracker.Run(args[0]);
                if (args.Length != 1) throw new Exception("Open the helper from PRISM, or double-click it to install.");
                Request request = DraftCodec.Decode(args[0], DateTime.UtcNow);
                using (var mutex = new Mutex(false, @"Local\PRISM.OutlookHelper.Compose")) {
                    bool acquired;
                    try { acquired = mutex.WaitOne(0); } catch (AbandonedMutexException) { acquired = true; }
                    if (!acquired) throw new Exception("Finish the current PRISM Outlook request, then try again.");
                    try {
                        Type type = Type.GetTypeFromProgID("Outlook.Application");
                        if (type == null) throw new Exception("Use Outlook Classic for Windows with the helper, or choose Outlook desktop app in PRISM.");
                        object outlook = Activator.CreateInstance(type);
                        try { OutlookComposer.Open(outlook, request); }
                        finally { if (Marshal.IsComObject(outlook)) Marshal.ReleaseComObject(outlook); }
                    } finally { mutex.ReleaseMutex(); }
                }
                return 0;
            } catch (Exception) {
                // Never include request payloads or recipient content in diagnostics.
                MessageBox.Show(setup
                    ? "The helper setup could not finish. Close other PRISM helper windows and exit the tray tracker before trying again. Your organisation may restrict installing desktop integrations. You can continue using Outlook desktop app in PRISM."
                    : "The PRISM request could not finish. Check that classic Outlook is installed and configured, and refresh PRISM before retrying.\n\nFor reply tracking, return to Settings → Reply tracking and reconnect. To prepare drafts, choose Outlook desktop app or use View draft → Copy formatted message.", Title, MessageBoxButtons.OK, MessageBoxIcon.Warning);
                return 1;
            }
        }
    }
}
