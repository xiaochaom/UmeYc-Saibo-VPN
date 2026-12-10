declare module "qrcode-generator" {
  interface QrCode {
    addData(data: string): void;
    make(): void;
    getModuleCount(): number;
    isDark(row: number, column: number): boolean;
  }

  export default function qrcode(typeNumber: number, errorCorrectionLevel: string): QrCode;
}
