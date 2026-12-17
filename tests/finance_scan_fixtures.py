"""Synthetic statement PDFs shared by HTTP and browser acceptance."""
import io


def sample_pdf(*, shift: int = 0, pages: int = 1, two_groups: bool = False) -> bytes:
    from reportlab.pdfgen import canvas

    result = io.BytesIO()
    page = canvas.Canvas(result)
    for number in range(1, pages + 1):
        page.drawString(40, 780, "Synthetic statement")
        page.drawString(440, 780, f"Seite {number} / 2")
        page.drawString(40, 710, "Konto K-001")
        if shift:
            page.drawString(40, 620, "02.11.2026")
            page.drawString(160, 620, "Inserted transaction")
            page.drawString(470, 620, "+5,00")
        page.drawString(40, 620 - shift, "03.11.2026")
        page.drawString(160, 620 - shift, "Sensitive-looking synthetic text")
        page.drawString(470, 620 - shift, "+125,00")
        page.drawString(160, 604 - shift, "Continuation of synthetic entry")
        page.drawString(40, 575 - shift, "04.11.2026")
        page.drawString(160, 575 - shift, "Second counterparty")
        page.drawString(470, 575 - shift, "-15,00")
        if two_groups:
            page.drawString(160, 559 - shift, "Continuation of second synthetic entry")
        page.showPage()
    page.save()
    return result.getvalue()
