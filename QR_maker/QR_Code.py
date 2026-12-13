# pip install qrcode[pil]
import qrcode

qr = qrcode.QRCode(
    error_correction=qrcode.constants.ERROR_CORRECT_M,
    box_size=20,
    border=4, 
)
qr.add_data("https://gateftuntirta.biz.id/register")
img = qr.make_image(fill_color="black", back_color="white")
img.save("qr_registration_gate.png")