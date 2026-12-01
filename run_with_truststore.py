import truststore; truststore.inject_into_ssl()   # use the Windows certificate store (SSL-inspecting networks)

# Dashboard: copy everything the uploader prints to the dashboard, without changing the uploader itself
import uploader_dashboard
from ytuploader import forms

for _name in ("write_print", "write_err"):
    def _wrap(original):
        def wrapper(self, text):
            try:
                uploader_dashboard.feed(text)
            except Exception:
                pass  # the dashboard must never break the uploader
            return original(self, text)
        return wrapper
    setattr(forms.FRC_Uploader, _name, _wrap(getattr(forms.FRC_Uploader, _name)))

# Account selector's "New Account": use sign_in.py's sign-in (the uploader's own one fails on this network setup)
import sign_in
from PyQt5 import QtCore, QtWidgets


def _new_account(self):
    try:
        sign_in.sign_in()
    except Exception as error:
        print(f"Sign-in failed: {error}")
        QtWidgets.QMessageBox.warning(None, "DJGreen Event Uploader", f"Google sign-in did not complete:\n{error}")
        return  # stay on the selector so it can be retried
    QtCore.QCoreApplication.instance().quit()


forms.YouTubeSelector._new_action = _new_account

_port = uploader_dashboard.start()
print(f"Dashboard: http://localhost:{_port}" if _port else "Dashboard: no free port (8765-8784)")
if _port and uploader_dashboard.LAN:
    for _ip in uploader_dashboard.lan_addresses():
        print(f"Dashboard for other computers on the network: http://{_ip}:{_port}")

from ytuploader.main import main
main()
