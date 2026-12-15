from PIL import Image, ImageDraw, ImageFont

img = Image.new("RGBA", (256, 256), (0, 0, 0, 0))
d = ImageDraw.Draw(img)
d.rounded_rectangle((16, 16, 240, 240), radius=44, fill=(14, 99, 156, 255))
d.rounded_rectangle((16, 16, 240, 240), radius=44, outline=(255, 255, 255, 60), width=4)
try:
    font = ImageFont.truetype("segoeuib.ttf", 130)
except Exception:
    font = ImageFont.load_default()
d.text((128, 118), "FS", font=font, fill=(255, 255, 255, 255), anchor="mm")
d.polygon([(128, 196), (176, 226), (128, 256 - 8)], fill=(137, 209, 133, 255))
img.save("app.ico",
         sizes=[(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (16, 16)])
print("app.ico создан")