import { userRoute } from "@/lib/api"
import { audit } from "@/lib/db"
import { buildWorkbook } from "@/lib/excel"

export const GET = userRoute(async (_request, user) => {
  const buffer = await buildWorkbook()
  await audit(user, "export.xlsx")
  const date = new Date().toISOString().slice(0, 10)
  return new Response(new Uint8Array(buffer), {
    headers: {
      "Content-Type": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
      "Content-Disposition": `attachment; filename="procurement-contacts-${date}.xlsx"`,
      "Cache-Control": "no-store",
    },
  })
})
