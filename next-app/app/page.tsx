'use client';

import { useEffect, useMemo, useRef, useState } from 'react';

type Word = {
  text: string;
  x0_px: number;
  x1_px: number;
  top_px: number;
  bottom_px: number;
};

type Char = {
  text: string;
  x0_px: number;
  x1_px: number;
  top_px: number;
  bottom_px: number;
};

type PageData = {
  page: number;
  text: string;
  words: Word[];
  chars: Char[];
  page_width_px: number;
  page_height_px: number;
};

type MissingBox = {
  text?: string;
  ocr_text?: string;
  x0_px: number;
  x1_px: number;
  top_px: number;
  bottom_px: number;
};

type ComparePage = {
  page: number;
  total_words: number;
  detected_words: number;
  rate: number;
  missing_boxes: MissingBox[];
};

type OcrCompare = {
  overall_rate: number;
  total_words: number;
  detected_words: number;
  pages: ComparePage[];
};

type OcrDiffBox = {
  x0_px: number;
  x1_px: number;
  top_px: number;
  bottom_px: number;
  pdf_text?: string;
  png_text?: string;
  reason?: string;
};

type OcrDiffPage = {
  page: number;
  png_filename: string;
  diff_boxes: OcrDiffBox[];
  total_pdf: number;
  total_png: number;
  matched: number;
  match_rate: number;
  pdf_ocr_cer: number;
  pdf_ocr_wer: number;
  png_ocr_cer: number;
  png_ocr_wer: number;
  pdf_detected: number;
  png_detected: number;
  digital_total: number;
  pdf_detect_rate: number;
  png_detect_rate: number;
};

type OcrDiff = {
  png_dpi: number;
  total_pdf: number;
  total_png: number;
  matched: number;
  overall_match_rate: number;
  pdf_ocr_cer: number;
  pdf_ocr_wer: number;
  png_ocr_cer: number;
  png_ocr_wer: number;
  digital_total: number;
  pdf_detected: number;
  png_detected: number;
  pdf_detect_rate: number;
  png_detect_rate: number;
  pages: OcrDiffPage[];
};

type UploadResponse = {
  success: boolean;
  preview?: {
    filename: string;
    pdf_filename?: string;
    original_filename?: string;
    text_data: PageData[];
    ocr_compare?: OcrCompare;
    ocr_diff?: OcrDiff;
    image_text_report?: string;
    render_dpi?: number;
    text_dpi?: number;
  };
  files?: {
    filename: string;
    pdf_filename?: string;
    original_filename?: string;
    image_text_report?: string;
  }[];
  csv_filename?: string;
  combined_image_text_report?: string;
};

type SearchResponse = {
  success: boolean;
  results: { page: number; matches: { position: number; length: number }[]; count: number }[];
  total_matches: number;
};

const DEFAULT_TEXT_DPI = 72;

export default function Page() {
  const apiBase = process.env.NEXT_PUBLIC_API_BASE || 'http://127.0.0.1:5000';

  const [filename, setFilename] = useState<string | null>(null);
  const [displayName, setDisplayName] = useState<string | null>(null);
  const [textData, setTextData] = useState<PageData[] | null>(null);
  const [renderDpi, setRenderDpi] = useState<number | null>(null);
  const [searchTerm, setSearchTerm] = useState('');
  const [currentPage, setCurrentPage] = useState(1);
  const [results, setResults] = useState<SearchResponse | null>(null);
  const [ocrCompare, setOcrCompare] = useState<OcrCompare | null>(null);
  const [ocrDiff, setOcrDiff] = useState<OcrDiff | null>(null);
  const [imageReport, setImageReport] = useState<string | null>(null);
  const [csvReport, setCsvReport] = useState<string | null>(null);
  const [combinedReport, setCombinedReport] = useState<string | null>(null);
  const [fileCount, setFileCount] = useState<number>(0);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [imageWidth, setImageWidth] = useState(0);
  const stageRef = useRef<HTMLDivElement | null>(null);
  const imageRef = useRef<HTMLImageElement | null>(null);

  const totalPages = textData?.length || 0;
  const pageData = textData?.find((p) => p.page === currentPage) || null;

  const renderScale = useMemo(() => {
    const effectiveRenderDpi = renderDpi || DEFAULT_TEXT_DPI;
    return effectiveRenderDpi / DEFAULT_TEXT_DPI;
  }, [renderDpi]);

  const displayScale = useMemo(() => {
    if (!pageData) return renderScale;
    if (imageWidth > 0) {
      return imageWidth / pageData.page_width_px;
    }
    return renderScale;
  }, [pageData, renderScale, imageWidth]);

  const highlightRects = useMemo(() => {
    if (!pageData || !results || !searchTerm) return [];

    const pageResults = results.results.find((r) => r.page === currentPage);
    if (!pageResults) return [];

    const chars = pageData.chars || [];
    const words = pageData.words || [];
    const searchLower = searchTerm.toLowerCase().trim();
    if (!searchLower) return [];

    const rects: { left: number; top: number; width: number; height: number }[] = [];

    if (chars.length > 0) {
      const fullText = chars.map((c) => c.text || '').join('');
      const fullLower = fullText.toLowerCase();
      let start = 0;

      while (true) {
        const pos = fullLower.indexOf(searchLower, start);
        if (pos === -1) break;

        const matched = chars.slice(pos, pos + searchTerm.length);
        if (matched.length > 0) {
          let minX0 = matched[0].x0_px;
          let maxX1 = matched[0].x1_px;
          let minTop = matched[0].top_px;
          let maxBottom = matched[0].bottom_px;

          matched.forEach((ch) => {
            minX0 = Math.min(minX0, ch.x0_px);
            maxX1 = Math.max(maxX1, ch.x1_px);
            minTop = Math.min(minTop, ch.top_px);
            maxBottom = Math.max(maxBottom, ch.bottom_px);
          });

          rects.push({
            left: minX0 * displayScale,
            top: minTop * displayScale,
            width: Math.max((maxX1 - minX0) * displayScale, 2),
            height: Math.max((maxBottom - minTop) * displayScale, 6)
          });
        }

        start = pos + 1;
      }
    } else {
      let fullText = '';
      const wordIndices: { word: Word; start: number; end: number }[] = [];

      words.forEach((word) => {
        const startPos = fullText.length;
        if (fullText.length > 0 && !fullText.endsWith(' ') && !fullText.endsWith('\n')) {
          fullText += ' ';
        }
        fullText += word.text || '';
        const endPos = fullText.length;
        wordIndices.push({ word, start: startPos, end: endPos });
      });

      let searchIndex = 0;
      while (true) {
        const pos = fullText.toLowerCase().indexOf(searchLower, searchIndex);
        if (pos === -1) break;

        const matchEnd = pos + searchTerm.length;
        const relevant = wordIndices.filter((wi) => wi.start < matchEnd && wi.end > pos);

        if (relevant.length > 0) {
          let minX0 = relevant[0].word.x0_px;
          let maxX1 = relevant[0].word.x1_px;
          let minTop = relevant[0].word.top_px;
          let maxBottom = relevant[0].word.bottom_px;

          relevant.forEach((wi) => {
            minX0 = Math.min(minX0, wi.word.x0_px);
            maxX1 = Math.max(maxX1, wi.word.x1_px);
            minTop = Math.min(minTop, wi.word.top_px);
            maxBottom = Math.max(maxBottom, wi.word.bottom_px);
          });

          rects.push({
            left: minX0 * displayScale,
            top: minTop * displayScale,
            width: Math.max((maxX1 - minX0) * displayScale, 2),
            height: Math.max((maxBottom - minTop) * displayScale, 6)
          });
        }

        searchIndex = pos + 1;
      }
    }

    return rects;
  }, [pageData, results, searchTerm, currentPage, displayScale]);

  const diffRects = useMemo(() => {
    if (!pageData || !ocrDiff) return [];
    const pageDiff = ocrDiff.pages.find((p) => p.page === currentPage);
    if (!pageDiff) return [];

    return pageDiff.diff_boxes.map((box) => ({
      left: box.x0_px * displayScale,
      top: box.top_px * displayScale,
      width: Math.max((box.x1_px - box.x0_px) * displayScale, 2),
      height: Math.max((box.bottom_px - box.top_px) * displayScale, 6),
      pdfText: box.pdf_text || '',
      pngText: box.png_text || '',
      reason: box.reason || ''
    }));
  }, [pageData, ocrDiff, currentPage, displayScale]);

  const handleUpload = async (files: FileList) => {
    setError(null);
    setLoading(true);
    setResults(null);
    setSearchTerm('');
    setOcrCompare(null);
    setOcrDiff(null);
    setImageReport(null);
    setCsvReport(null);
    setCombinedReport(null);
    setFileCount(0);

    const formData = new FormData();
    Array.from(files).forEach((file) => formData.append('files', file));

    try {
      console.log(`${apiBase}/upload`);
      const response = await fetch(`${apiBase}/upload`, {
        method: 'POST',
        body: formData
      });

      const data: UploadResponse = await response.json();

      if (!data.success || !data.preview) {
        throw new Error('アップロードに失敗しました');
      }

      const preview = data.preview;
      const pdfFilename = preview.pdf_filename || preview.filename;
      const originalName = preview.original_filename || files[0]?.name || pdfFilename;
      setFilename(pdfFilename);
      setDisplayName(originalName);
      setTextData(preview.text_data);
      setRenderDpi(preview.render_dpi || null);
      setOcrCompare(preview.ocr_compare || null);
      setOcrDiff(preview.ocr_diff || null);
      setImageReport(preview.image_text_report || null);
      setCsvReport(data.csv_filename || null);
      setCombinedReport(data.combined_image_text_report || null);
      setFileCount(data.files?.length || 1);
      setCurrentPage(1);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'エラーが発生しました');
    } finally {
      setLoading(false);
    }
  };

  const handleSearch = async () => {
    if (!textData || !searchTerm.trim()) return;

    setError(null);
    setLoading(true);

    try {
      const response = await fetch(`${apiBase}/search`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ search_term: searchTerm, text_data: textData })
      });

      const data: SearchResponse = await response.json();

      if (!data.success) {
        throw new Error('検索に失敗しました');
      }

      setResults(data);
    } catch (err) {
      setError(err instanceof Error ? err.message : '検索エラーが発生しました');
    } finally {
      setLoading(false);
    }
  };

  const clearSearch = () => {
    setSearchTerm('');
    setResults(null);
    setError(null);
  };

  useEffect(()=> {
    if (results && results.results.length > 0) {
      setCurrentPage(results.results[0].page);
    }
  }, [results]);

  const pageCompare = ocrCompare?.pages.find((p) => p.page === currentPage) || null;
  const pageDiff = ocrDiff?.pages.find((p) => p.page === currentPage) || null;

  const naturalWidth = pageData ? pageData.page_width_px * renderScale : undefined;
  const naturalHeight = pageData ? pageData.page_height_px * renderScale : undefined;

  useEffect(() => {
    const img = imageRef.current;
    if (!img) return;

    const updateWidth = () => {
      setImageWidth(img.clientWidth);
    };

    updateWidth();
    const observer = new ResizeObserver(updateWidth);
    observer.observe(img);
    return () => observer.disconnect();
  }, [currentPage, filename, renderScale]);

  return (
    <div className="container">
      <div className="header">
        <h1>PDF検索・ハイライト</h1>
        <p>LaTeX由来のPDFでも確実に表示するため、サーバー側で画像化して描画します。</p>
      </div>

      <div className="section">
        <label className="upload">
          <input
            type="file"
            accept=".pdf,.pptx,.docx,.xls,.xlsx,.txt,.md"
            multiple
            onChange={(event) => {
              const files = event.target.files;
              if (files && files.length > 0) {
                void handleUpload(files);
              }
            }}
          />
          {displayName || filename ? `✓ ${displayName || filename}` : 'PDFファイルを選択'}
        </label>
        {fileCount > 1 && <div className="results info">アップロード済み: {fileCount}ファイル（プレビューは先頭のみ）</div>}
      </div>

      <div className="section">
        <div className="search-row">
          <input
            type="text"
            placeholder="検索する文字列を入力"
            value={searchTerm}
            onChange={(event) => setSearchTerm(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === 'Enter') {
                void handleSearch();
              }
            }}
            disabled={!textData}
          />
          <button className="button" onClick={() => void handleSearch()} disabled={!textData || !searchTerm.trim()}>
            検索
          </button>
          <button className="button secondary" onClick={clearSearch} disabled={!textData}>
            クリア
          </button>
        </div>
        {results && (
          <div className="results">
            検索結果: {results.total_matches}件の一致（{results.results.length}ページ）
          </div>
        )}
        {ocrCompare && (
          <div className="results">
            OCR検出率: {ocrCompare.overall_rate.toFixed(1)}%（検出 {ocrCompare.detected_words} / {ocrCompare.total_words}）
            {pageCompare && (
              <>
                {' '}| ページ {currentPage}: {pageCompare.rate.toFixed(1)}%（検出 {pageCompare.detected_words} / {pageCompare.total_words}）
              </>
            )}
          </div>
        )}
        {ocrDiff && (
          <div className="results info">
            PDF OCR vs PNG OCR 一致率: {ocrDiff.overall_match_rate.toFixed(1)}%（一致 {ocrDiff.matched} / {ocrDiff.total_pdf}）
            {pageDiff && (
              <>
                {' '}| ページ {currentPage}: {pageDiff.match_rate.toFixed(1)}%（一致 {pageDiff.matched} / {pageDiff.total_pdf}）
              </>
            )}
          </div>
        )}
        {ocrDiff && (
          <div className="results info">
            文字誤り率(PDF/PNG): {ocrDiff.pdf_ocr_cer.toFixed(1)}% / {ocrDiff.png_ocr_cer.toFixed(1)}%
            {' '}| 単語誤り率(PDF/PNG): {ocrDiff.pdf_ocr_wer.toFixed(1)}% / {ocrDiff.png_ocr_wer.toFixed(1)}%
            {pageDiff && (
              <>
                {' '}| ページ {currentPage} 文字誤り率(PDF/PNG): {pageDiff.pdf_ocr_cer.toFixed(1)}% / {pageDiff.png_ocr_cer.toFixed(1)}%
                {' '}| ページ {currentPage} 単語誤り率(PDF/PNG): {pageDiff.pdf_ocr_wer.toFixed(1)}% / {pageDiff.png_ocr_wer.toFixed(1)}%
              </>
            )}
          </div>
        )}
        {ocrDiff && (
          <div className="results info">
            デジタル文字一致率(PDF/PNG): {ocrDiff.pdf_detect_rate.toFixed(1)}% / {ocrDiff.png_detect_rate.toFixed(1)}%
            {' '}（検出 {ocrDiff.pdf_detected} / {ocrDiff.png_detected} , 総数 {ocrDiff.digital_total}）
            {pageDiff && (
              <>
                {' '}| ページ {currentPage} 一致率(PDF/PNG): {pageDiff.pdf_detect_rate.toFixed(1)}% / {pageDiff.png_detect_rate.toFixed(1)}%
                {' '}（検出 {pageDiff.pdf_detected} / {pageDiff.png_detected} , 総数 {pageDiff.digital_total}）
              </>
            )}
          </div>
        )}
        {(csvReport || imageReport) && (
          <div className="results info">
            {csvReport && (
              <>
                CSV: <a className="link" href={`${apiBase}/download/${csvReport}`} target="_blank" rel="noreferrer">ダウンロード</a>
              </>
            )}
            {imageReport && (
              <>
                {' '}| 画像文字一覧: <a className="link" href={`${apiBase}/download/${imageReport}`} target="_blank" rel="noreferrer">ダウンロード</a>
              </>
            )}
            {combinedReport && (
              <>
                {' '}| 全ファイル画像文字一覧: <a className="link" href={`${apiBase}/download/${combinedReport}`} target="_blank" rel="noreferrer">ダウンロード</a>
              </>
            )}
          </div>
        )}
        {error && <div className="error">{error}</div>}
        {loading && <div className="loading">処理中...</div>}
      </div>

      <div className="viewer">
        <div className="viewer-controls">
          <button
            className="button secondary"
            onClick={() => setCurrentPage((p) => Math.max(1, p - 1))}
            disabled={currentPage <= 1}
          >
            前のページ
          </button>
          <span>
            ページ {currentPage} / {totalPages || 1}
          </span>
          <button
            className="button secondary"
            onClick={() => setCurrentPage((p) => Math.min(totalPages || 1, p + 1))}
            disabled={currentPage >= totalPages}
          >
            次のページ
          </button>
        </div>

        {filename && pageData ? (
          <div ref={stageRef} className="page-stage">
            <div className="page-wrapper" style={{ maxWidth: naturalWidth }}>
            <img
              className="page-image"
              ref={imageRef}
              src={`${apiBase}/render/${filename}/${currentPage}.png`}
              alt={`PDF page ${currentPage}`}
              width={naturalWidth}
              height={naturalHeight}
            />
            {diffRects.map((rect, index) => (
              <div
                key={`diff-${rect.left}-${rect.top}-${index}`}
                className="diff-highlight"
                style={{
                  left: rect.left,
                  top: rect.top,
                  width: rect.width,
                  height: rect.height
                }}
              >
                {(rect.reason || rect.pdfText || rect.pngText) && (
                  <span className="diff-label">
                    {rect.reason ? `${rect.reason}` : '差分'}
                    {rect.pdfText ? ` | PDF: ${rect.pdfText}` : ''}
                    {rect.pngText ? ` | PNG: ${rect.pngText}` : ''}
                  </span>
                )}
              </div>
            ))}
            {highlightRects.map((rect, index) => (
              <div
                key={`${rect.left}-${rect.top}-${index}`}
                className="highlight"
                style={{
                  left: rect.left,
                  top: rect.top,
                  width: rect.width,
                  height: rect.height
                }}
              />
            ))}
            </div>
          </div>
        ) : (
          <div className="loading">PDFをアップロードしてください</div>
        )}
      </div>
    </div>
  );
}
