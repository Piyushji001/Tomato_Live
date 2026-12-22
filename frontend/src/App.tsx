import { Compass } from "lucide-react";
import { lazy } from "react";
import { BrowserRouter, Route, Routes } from "react-router";
import { Layout } from "./components/Layout";
import { ToastProvider } from "./components/ToastProvider";
import { ButtonLink, EmptyState } from "./components/ui";
import { SessionProvider } from "./lib/SessionProvider";
import { HomePage } from "./pages/HomePage";
import { LoginPage } from "./pages/LoginPage";

// Each role screen is its own chunk, loaded on first visit (the Overview ships with the main bundle).
const CustomerPage = lazy(() => import("./pages/customer/CustomerPage").then((m) => ({ default: m.CustomerPage })));
const OrderPage = lazy(() => import("./pages/customer/OrderPage").then((m) => ({ default: m.OrderPage })));
const RestaurantPage = lazy(() => import("./pages/restaurant/RestaurantPage").then((m) => ({ default: m.RestaurantPage })));
const RiderPage = lazy(() => import("./pages/rider/RiderPage").then((m) => ({ default: m.RiderPage })));
const OpsPage = lazy(() => import("./pages/ops/OpsPage").then((m) => ({ default: m.OpsPage })));

function NotFound() {
  return (
    <EmptyState
      icon={Compass}
      title="Page not found"
      description="That page does not exist."
      action={<ButtonLink to="/">Back to overview</ButtonLink>}
    />
  );
}

export function App() {
  return (
    <SessionProvider>
      <ToastProvider>
        <BrowserRouter>
          <Routes>
            <Route element={<Layout />}>
              <Route index element={<HomePage />} />
              <Route path="login" element={<LoginPage />} />
              <Route path="customer" element={<CustomerPage />} />
              <Route path="orders/:orderId" element={<OrderPage />} />
              <Route path="restaurant" element={<RestaurantPage />} />
              <Route path="rider" element={<RiderPage />} />
              <Route path="ops" element={<OpsPage />} />
              <Route path="*" element={<NotFound />} />
            </Route>
          </Routes>
        </BrowserRouter>
      </ToastProvider>
    </SessionProvider>
  );
}
