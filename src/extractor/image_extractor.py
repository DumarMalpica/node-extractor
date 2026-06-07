from __future__ import annotations

import io
import logging
from pathlib import Path
from typing import List, Optional

from PIL import Image as PILImage
from pypdf import PdfReader

from src.models.schemas import BoundingBox, ImageElement

logger = logging.getLogger(__name__)


class ImageExtractor:
    MIN_SIZE = 50  # pixels minimum in each dimension

    def __init__(self, pdf_path: str, output_dir: str, doc_hash: str, max_pages: Optional[int] = None):
        self.pdf_path = pdf_path
        self.output_dir = Path(output_dir)
        self.doc_hash = doc_hash
        self.max_pages = max_pages
        self.output_dir.mkdir(parents=True, exist_ok=True)

    def extract(self) -> List[ImageElement]:
        elements: List[ImageElement] = []
        reader = PdfReader(self.pdf_path)
        pages = reader.pages[: self.max_pages] if self.max_pages else reader.pages

        for page_idx, page in enumerate(pages):
            page_num = page_idx + 1
            try:
                page_elements = self._extract_page(page, page_num)
                elements.extend(page_elements)
            except Exception as e:
                logger.warning("página %d (imágenes): %s", page_num, e)

        return elements

    def _extract_page(self, page, page_num: int) -> List[ImageElement]:
        elements: List[ImageElement] = []

        try:
            page_images = page.images
        except Exception:
            return elements

        for idx, img_obj in enumerate(page_images):
            try:
                raw_data = img_obj.data
                pil_img = PILImage.open(io.BytesIO(raw_data))
                width, height = pil_img.size

                if width < self.MIN_SIZE or height < self.MIN_SIZE:
                    continue

                # Determine save format: normalize JPEG2000 → PNG
                fmt = pil_img.format or "PNG"
                if fmt in ("JPEG2000", "J2K"):
                    fmt = "PNG"
                    ext = "png"
                elif fmt == "JPEG":
                    ext = "jpg"
                else:
                    ext = fmt.lower()

                filename = f"{self.doc_hash[:16]}_{page_num}_{idx}.{ext}"
                file_path = self.output_dir / filename

                # Convert to RGB if needed before saving
                save_img = pil_img
                if fmt == "PNG" and pil_img.mode not in ("RGB", "RGBA", "L", "P"):
                    save_img = pil_img.convert("RGB")
                    fmt = "JPEG"
                    ext = "jpg"
                    filename = f"{self.doc_hash[:16]}_{page_num}_{idx}.{ext}"
                    file_path = self.output_dir / filename

                save_img.save(str(file_path), format=fmt)

                # pypdf does not expose the page-coordinate bbox for embedded images;
                # use a placeholder derived from the page mediabox dimensions.
                bbox = self._estimate_bbox(page, width, height)

                elements.append(
                    ImageElement(
                        file_path=str(file_path),
                        page=page_num,
                        bbox=bbox,
                        format=ext,
                        width=width,
                        height=height,
                    )
                )
            except Exception as e:
                logger.warning("página %d, imagen %d: %s", page_num, idx, e)

        return elements

    def _estimate_bbox(self, page, img_width: int, img_height: int) -> BoundingBox:
        """Return a best-effort bbox. pypdf doesn't expose placement coordinates,
        so we use the page's mediabox as the outer bound."""
        try:
            mb = page.mediabox
            return BoundingBox(
                x0=float(mb.left),
                y0=float(mb.bottom),
                x1=float(mb.right),
                y1=float(mb.top),
            )
        except Exception:
            return BoundingBox(x0=0.0, y0=0.0, x1=float(img_width), y1=float(img_height))
