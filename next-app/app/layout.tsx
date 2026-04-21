import './globals.css';

export const metadata = {
  title: 'PDF Search Highlight',
  description: 'Upload a PDF, search text, and highlight matches.'
};

export default function RootLayout({
  children
}: {
  children: React.ReactNode;
}) {
  return (
    <html lang="ja">
      <body>{children}</body>
    </html>
  );
}
