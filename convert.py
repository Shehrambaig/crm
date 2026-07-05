from PIL import Image

# 1. Open the uploaded webp image
input_path = "/Users/shehrambaig/PycharmProjects/crm/web/logo/img.png"
output_path = "/Users/shehrambaig/PycharmProjects/crm/web/logo/twilio_branded_logo.bmp"

with Image.open(input_path) as img:
    # 2. Convert to RGBA mode to ensure 32-bit depth (8 bits each for R, G, B, A)
    img_rgba = img.convert("RGBA")

    # 3. Resize precisely to 256x256 using a high-quality resampling filter
    resized_img = img_rgba.resize((256, 256), Image.Resampling.LANCZOS)

    # 4. Save as a BMP file
    resized_img.save(output_path, format="BMP")

print(f"Success! Compliant 32-bit 256x256 BMP saved to: {output_path}")