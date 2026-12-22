import React from 'react';

const Layout = ({ children }: { children: React.ReactNode }) => {
  return (
    <div className="min-h-screen bg-gray-50 flex flex-col">
      <header className="bg-white border-b border-gray-200 px-6 py-4">
        <div className="max-w-7xl mx-auto flex justify-between items-center">
          <h1 className="text-xl font-bold text-gray-900">ContactsCraft</h1>
          <nav className="space-x-4">
            <button className="text-sm font-medium text-gray-600 hover:text-gray-900">Contacts</button>
            <button className="text-sm font-medium text-gray-600 hover:text-gray-900">Groups</button>
            <button className="text-sm font-medium text-gray-600 hover:text-gray-900">Sync</button>
          </nav>
        </div>
      </header>
      <main className="flex-grow max-w-7xl mx-w-7xl w-full mx-auto p-6">
        {children}
      </main>
      <footer className="bg-white border-t border-gray-200 px-6 py-4">
        <div className="max-w-7xl mx-auto text-center text-xs text-gray-400">
          © 2026 ContactsCraft • Local-first Privacy
        </div>
      </footer>
    </div>
  );
};

export default Layout;
