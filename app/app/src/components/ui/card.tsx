import React from 'react';

const Card = ({ title, value, icon }: { title: string; value: string; icon: string }) => (
  <div className="bg-white p-6 rounded-xl shadow-sm border border-gray-200">
    <div className="flex items-center justify-between">
      <span className="text-sm font-medium text-gray-500 uppercase tracking-wider">{title}</span>
      <div className="p-2 bg-gray-50 rounded-lg text-gray-400">
        {/* Using text placeholder for icon for now */}
        <span className="text-xs">{icon}</span>
      </div>
    </div>
    <div className="mt-2 text-2xl font-semibold text-gray-900">{value}</div>
  </div>
);

export default Card;
