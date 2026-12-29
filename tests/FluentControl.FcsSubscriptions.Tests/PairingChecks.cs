using System.Text.Json;

internal static class PairingChecks
{
    internal static void Run(Action<bool,string> check)
    {
        const string id = "c3-bh1750-010203040506";
        string owner = new('a', 32), reader = new('b', 32), challenge = new('c', 32);
        string admin = new('d', 64), read = new('e', 64);
        string physical = id, epoch = "";
        bool legacy = false, discovery = false, mismatch = false, available = true, badGrant = false;
        int claims = 0, writes = 0, wipes = 0;
        var directory = Directory.CreateTempSubdirectory("fc-pairing-").FullName;
        var file = Path.Combine(directory, "access", id + ".json");
        var mobile = Path.Combine(directory, "mobile-quick.json");
        JsonElement Json(object data) => JsonSerializer.SerializeToElement(data);
        JsonElement Result(object body) => Json(new { protocol = "fcs-node/2", deviceId = physical, ok = true,
            extensions = new Dictionary<string,object>{{"fcs.access",body}} });
        JsonElement Wire(string command, string? payload, FcsAccess? access)
        {
            if (command == "PING") return Json(new { protocol = "fc-light-usb/1", sourceId = physical,
                management = "fc-device/1", operations = new[] { "ownership.claim", "ownership.clear" } });
            if (command == "CHALLENGE") return Json(new { deviceId = physical, ownershipId = epoch, challenge, clearRequired = legacy });
            using var doc = JsonDocument.Parse(payload!);
            var op = doc.RootElement.GetProperty("operation").GetString();
            var args = doc.RootElement.GetProperty("arguments");
            if (op == "ownership.clear")
            {
                if (args.GetProperty("confirm").GetString() != "ERASE " + id || args.GetProperty("deviceId").GetString() != id ||
                    args.GetProperty("challenge").GetString() != challenge) throw new Exception("Missing erase confirmation");
                wipes++;
                epoch = "";
                return Result(new { cleared = true, apSsid = "FC-WU-DRW-NA", setupPassword = new string('1',32), claimCode = "00012345" });
            }
            if (op == "ownership.claim")
            {
                if (access != null || epoch != "" || legacy || args.GetProperty("challenge").GetString() != challenge ||
                    args.GetProperty("deviceId").GetString() != id || args.GetProperty("upload").GetBoolean())
                    throw new Exception("Unsafe automatic claim");
                claims++;
                epoch = owner;
                return Result(new { version = 1, deviceId = physical, ownershipId = owner, readerId = reader,
                    ownerKey = admin, readKey = read, upload = badGrant });
            }
            if (command != "FC" || access == null || !access.Scope.ControlAllowed)
                throw new Exception("Unsigned management request");
            // Exercise the same grant reload and challenge binding as the serial transport.
            access.UsbPayload(Wire("CHALLENGE", null, null), Guid.NewGuid().ToString("N"), command, payload!, directory);
            if (op == "ownership.list") return Result(new { discoveryEnabled = discovery, readers = new[] {
                new { readerId = mismatch ? owner : reader, upload = false } } });
            if (op == "ownership.discovery")
            {
                writes++;
                discovery = args.GetProperty("enabled").GetBoolean();
                return Result(new { discoveryEnabled = discovery });
            }
            if (op == "operations.list") return Json(new { protocol = "fcs-node/2", deviceId = id, ok = true,
                operations = new[] { "sensors.list", "data.read" }.Select(name => new {
                    id = name, state = "available", access = "read", transports = new[] { "usb" } }) });
            if (op == "sensors.list") return Json(new { protocol = "fcs-node/2", deviceId = id, ok = true,
                sensors = new[] { new { id = "ambient-01", signals = new[] {
                    new { id = "illuminance", valueType = "number", readable = available, unit = "lx" } } } } });
            throw new Exception("Unexpected USB operation");
        }
        FcsPairingResult Run(string operation, object? args = null) =>
            FcsPairing.Run(directory, id, operation, args == null ? default : Json(args), Wire);
        void Reject(Action action, string name)
        {
            try { action(); }
            catch (InvalidDataException) { check(true, name); return; }
            throw new Exception(name);
        }
        try
        {
            var claim = new { confirm = "CLAIM " + id };
            check(FcsPairing.SetupName(id) == "FC-WU-DRW-NA" &&
                FcsPairing.SetupName("c3-bh1750-000000000136") == "FC-GE-LJ3-GO" &&
                FcsPairing.SetupName("c3-bh1750-000000000a37") == "FC-YU-GBY-BA" &&
                FcsPairing.ValidSetupName(id, "FCS-040506") && !FcsPairing.ValidSetupName(id, "FCS-040507") &&
                !FcsPairing.ValidSetupName(id, "FC-GE-LJ3-GO"), "board-specific Wi-Fi label and legacy compatibility");
            var pin = new { ownershipId = owner, readerId = reader };
            check(Run("usb.probe").State == "empty" && claims == 0 && !File.Exists(file), "inspection has no side effects");
            Reject(() => Run("usb.claim", new { confirm = "CLAIM other" }), "exact board confirmation");
            Reject(() => Run("usb.claim", new { claim.confirm, upload = true }), "cannot opt into cloud");
            Reject(() => Run("usb.clear", claim), "no wipe operation");
            physical = "c3-bh1750-060504030201";
            Reject(() => Run("usb.claim", claim), "wrong serial identity");
            physical = id;
            legacy = true;
            check(Run("usb.claim", claim).State == "legacy" && claims == 0, "legacy configuration cannot be taken over");
            legacy = false;
            epoch = owner;
            check(Run("usb.probe").State == "foreign" && Run("usb.claim", claim).State == "changed" && claims == 0, "foreign board blocked");
            var resetPin = Run("usb.probe").ResetPin;
            var clear = new { resetPin, confirm = "ERASE " + id };
            Reject(() => Run("usb.clear", new { resetPin, confirm = "ERASE other" }), "reset requires exact device");
            epoch = reader;
            check(Run("usb.clear", clear).State == "changed" && wipes == 0, "reset cannot follow changed owner");
            epoch = owner;
            var reset = Run("usb.clear", clear);
            check(reset.State == "cleared" && reset.ApSsid == "FC-WU-DRW-NA" && wipes == 1 && reset.SetupPassword != null &&
                reset.ClaimCode == "00012345" && !reset.ToString().Contains(reset.SetupPassword) &&
                !reset.ToString().Contains(reset.ClaimCode), "fixed hotspot and separate single-use claim code");
            var result = Run("usb.claim", claim);
            check(result.State == "owner" && result.DiscoveryEnabled == false && claims == 1 && writes == 0 &&
                FcsAccess.Load(directory, id, true)!.Scope == new FcsScope(owner, reader, false, true) &&
                !JsonSerializer.Serialize(result).Contains(admin), "private claim persisted and verified without disclosing the key");
            mismatch = true;
            check(Run("usb.mobile", pin).State == "unverified" && !File.Exists(mobile), "primary reader required");
            mismatch = false;
            check(Run("usb.mobile", new { ownershipId = owner, readerId = owner }).State == "changed", "stale mobile pin rejected");
            available = false;
            check(Run("usb.mobile", pin).State == "noLight" && !File.Exists(mobile), "unreadable signal not exported");
            available = true;
            check(Run("usb.mobile", pin).State == "mobile", "explicit mobile config");
            using var config = JsonDocument.Parse(File.ReadAllBytes(mobile));
            var signal = config.RootElement.GetProperty("signals").EnumerateArray().Single();
            check(config.RootElement.EnumerateObject().Count() == 3 && signal.EnumerateObject().Count() == 9 &&
                !signal.GetProperty("allowUpload").GetBoolean() && signal.GetProperty("readerId").GetString() == reader &&
                !File.ReadAllText(mobile).Contains(admin) && !File.ReadAllText(mobile).Contains(read), "single pinned local signal without credentials");
            check(Run("usb.discovery", new { pin.ownershipId, pin.readerId, enabled = true }).DiscoveryEnabled == true &&
                writes == 1, "owner discovery opt-in and readback");
            epoch = "";
            check(Run("usb.claim", claim).State == "stale" && claims == 1, "existing grant not overwritten on reset");
            File.Delete(file);
            badGrant = true;
            check(Run("usb.claim", claim).State == "uncertain" && !File.Exists(file) && claims == 2, "invalid grant neither persisted nor retried");
            var primary = false;
            Task<JsonElement> Lan(FcsAccess access, string path)
            {
                var rights = new { ownershipId = owner, readerId = reader, controlAllowed = primary, uploadAllowed = false };
                if (path == "/v2/node") return Task.FromResult(Result(rights));
                if (path != "/v2/data?sensorId=ambient-01&signalId=illuminance") throw new Exception("Unexpected LAN operation");
                return Task.FromResult(Json(new { protocol = "fcs-node/2", ok = true, deviceId = id, data = new[] {
                    new { sensorId = "ambient-01", signalId = "illuminance", unit = "lx", valueType = "number", valid = true, fresh = true,
                        extensions = new Dictionary<string,object>{{"fcs.observation", rights}} } } }));
            }
            FcsPairingResult Import(string key, bool upload = false)
            {
                var content = JsonSerializer.Serialize(new { version = 1, deviceId = id, ownershipId = owner,
                    readerId = reader, readKey = read, ownerKey = key, upload });
                return FcsPairing.LanAsync(directory, id, "access.import", Json(new { content }), Lan).GetAwaiter().GetResult();
            }
            Reject(() => Import(admin), "secondary reader cannot masquerade as owner");
            primary = true;
            Reject(() => Import(admin, true), "import refuses upload scope");
            check(!File.Exists(file) && Import(admin).State == "imported" && Import(admin).State == "imported",
                "signed LAN import works without a serial connection and is idempotent");
            check(Import(new string('8',64)).State == "stale" && File.ReadAllText(file).Contains(admin), "never replace a different local key");
            check(FcsPairing.LanAsync(directory, id, "access.mobile", Json(pin), Lan).GetAwaiter().GetResult().State == "mobile",
                "wireless mobile selection requires the pinned primary reader and fresh lux");
        }
        finally { Directory.Delete(directory, recursive: true); }
    }
}
