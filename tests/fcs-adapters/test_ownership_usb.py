"""Guardrails before a serial action can open an AP, claim, or erase a board."""
import io
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools/gateway-adapters"))
import ownership_usb as client

ID="c3-bh1750-010203040506"


class Provisioning(unittest.TestCase):
    def test_public_label_and_legacy_match_only_the_selected_board(self):
        self.assertEqual(client.setup_name(ID), "FC-WU-DRW-NA")
        self.assertEqual(client.setup_name(ID, 1), "FC-WO-A35-JU")
        self.assertEqual(client.setup_name(ID, 65535), "FC-BO-QQJ-HU")
        self.assertFalse(client.valid_setup_name(ID, "FCS-040506", 1))
        for index in (True, -1, 65536, 1.5, "1", None):
            self.assertFalse(client.valid_setup_name(ID, "FC-WO-A35-JU", index))
        self.assertEqual(client.setup_name("c3-bh1750-000000000136"), "FC-GE-LJ3-GO")
        self.assertEqual(client.setup_name("c3-bh1750-000000000a37"), "FC-YU-GBY-BA")
        self.assertEqual(client.setup_name("c3-bh1750-ffffffffffff"), "FC-FO-27J-DO")
        self.assertTrue(client.valid_setup_name(ID, "FCS-040506"))
        for name in ("FC-GE-LJ3-GO", "fc-wu-drw-na", "FCS-040507", "", None):
            self.assertFalse(client.valid_setup_name(ID, name))
        with self.assertRaises(client.SetupError):
            client.setup_name(ID.upper())

    def test_reset_passwords_are_checked_and_never_printed(self):
        reply = dict(cleared=True, apSsid="FC-WU-DRW-NA", setupPassword="ABC23456HJ")
        args = ["tool","--port","COM7","--device",ID,"clear","--confirm-erase",ID]
        with patch.object(client,"manage",return_value=reply), patch.object(client,"open_port"), \
             patch.object(sys,"argv",args), patch.object(sys,"stdout",io.StringIO()) as out:
            client.main()
            self.assertNotIn(reply["setupPassword"],out.getvalue())
            for bad in ("ABC23456HI", "ABC23456H0", "ABC23456H", "０１２３４５６７８９", "a"*10, 12345678, None):
                reply["setupPassword"]=bad
                with self.assertRaises(client.SetupError):
                    client.main()
            reply["setupPassword"]="b"*32
            client.main()
            reply.update(nameIndex=1,apSsid="FC-WO-A35-JU")
            client.main()
            reply["apSsid"]="FCS-040506"
            with self.assertRaises(client.SetupError):
                client.main()
            reply["nameIndex"]=0
            client.main()
            self.assertNotIn(reply["setupPassword"],out.getvalue())

    def setUp(self):
        self.grant=dict(version=1,deviceId=ID,ownershipId="1"*32,readerId="2"*32,
                        readKey="3"*64,ownerKey="4"*64,upload=False)

    def test_stale_owner_and_wrong_target_denied_before_write(self):
        with patch.object(client,"challenge",return_value=dict(ownershipId="a"*32)), \
             patch.object(client,"open_port") as port:
            with self.assertRaises(client.SetupError):
                client.wire(port,ID,"FC","{}",self.grant)
            port.write.assert_not_called()
            with patch.object(client,"manage") as manage, patch.object(sys,"argv",
                     ["tool","--port","COM7","--device",ID,"clear","--confirm-erase",ID[:-1]+"7"]):
                with self.assertRaises(client.SetupError):
                    client.main()
                manage.assert_not_called()

    def test_cannot_overwrite_owner_or_forward_it_as_reader(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"access"/(ID+".json")
            client.persist(path,self.grant)
            with self.assertRaises(client.SetupError):
                client.persist(path,dict(self.grant,ownerKey="5"*64))
            self.assertEqual(client.read_file(path,ID),self.grant)
            with self.assertRaises(client.SetupError):
                client.read_file(path,ID,admin=False)

    def test_setup_never_prints_full_status_or_redirects_password(self):
        reply=dict(ok=True,apActive=True,apSsid="FCS-"+ID[-6:],setupPassword="1"*16,bindingKey="f"*64)
        with patch.object(client,"wire",return_value=reply) as wire, patch.object(sys,"stdout",io.StringIO()) as out:
            with self.assertRaises(client.SetupError):
                client.open_setup(None,ID,self.grant)
            wire.assert_not_called()
            with patch.object(out,"isatty",return_value=True):
                client.open_setup(None,ID,self.grant)
                self.assertIn(reply["setupPassword"],out.getvalue())
                self.assertNotIn(reply["bindingKey"],out.getvalue())
                self.assertNotIn(self.grant["ownerKey"],out.getvalue())
                reply["apSsid"]="FC-WU-DRW-NA"
                client.open_setup(None,ID,self.grant)
                self.assertIn("FC-WU-DRW-NA",out.getvalue())
                reply.update(nameIndex=1,apSsid="FC-WO-A35-JU")
                client.open_setup(None,ID,self.grant)
                self.assertIn("FC-WO-A35-JU",out.getvalue())
                reply["apSsid"]="wrong"
                with self.assertRaises(client.SetupError):
                    client.open_setup(None,ID,self.grant)
